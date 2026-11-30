#include <kcfg/Plan.h>

#include <algorithm>
#include <array>
#include <charconv>
#include <cstdint>
#include <set>
#include <utility>

namespace kcfg {
namespace {

using Text = std::string_view;
constexpr unsigned kMaxId = 65535;

struct Lines {
    explicit Lines(Text const text) : remaining{text} {}

    std::optional<Text> next() {
        if (remaining.empty()) return std::nullopt;
        auto const end = remaining.find('\n');
        auto const line = remaining.substr(0, end);
        remaining.remove_prefix(end == Text::npos ? remaining.size() : end + 1);
        ++number;
        return line;
    }

    std::unexpected<std::string> error(Text const description) const {
        return std::unexpected{"line " + std::to_string(number) + ": " + std::string{description}};
    }

private:
    Text remaining;
    std::size_t number{};
};

template<std::size_t N>
std::optional<std::array<Text, N>> fields(Text rest) {
    std::array<Text, N> values{};
    for (auto &value : values) {
        auto const end = rest.find('\t');
        if ((end == Text::npos) != (&value == &values.back())) return std::nullopt;
        value = rest.substr(0, end);
        if (end != Text::npos) rest.remove_prefix(end + 1);
    }
    return values;
}

template<typename T>
std::optional<T> number(Text const field) {
    if (field.empty()) return std::nullopt;
    T value{};
    auto const end = field.data() + field.size();
    auto const parsed = std::from_chars(field.data(), end, value);
    if (parsed.ec != std::errc{} or parsed.ptr != end) return std::nullopt;
    return value;
}

bool alphanumeric(char const c) {
    return (c >= 'a' and c <= 'z') or (c >= 'A' and c <= 'Z') or (c >= '0' and c <= '9');
}

bool identifierChar(char const c) { return alphanumeric(c) or c == '_'; }

bool symbolName(Text const name) {
    return name.starts_with("CONFIG_") and name.size() > 7
           and std::ranges::all_of(name.substr(7), identifierChar);
}

bool moduleName(Text const name) {
    if (name == "-") return true;
    return not name.empty() and identifierChar(name.front())
           and std::ranges::all_of(name, [](char const c) { return identifierChar(c) or c == '-'; });
}

bool cleanPath(Text path, Text const suffix) {
    if (not path.ends_with(suffix) or path.size() > 4095) return false;
    while (not path.empty()) {
        auto const slash = path.find('/');
        auto const part = path.substr(0, slash);
        if (part.empty() or part == "." or part == "..") return false;
        if (not std::ranges::all_of(part, [](char const c) {
                return identifierChar(c) or c == '-' or c == '+' or c == '.';
            })) return false;
        if (slash == Text::npos) return true;
        path.remove_prefix(slash + 1);
    }
    return false;
}

bool cleanText(Text const text) {
    return std::ranges::none_of(text, [](unsigned char const c) {
        return (c < 32 and c != '\n' and c != '\t') or c == 127;
    });
}

std::optional<Text> parseCampaignId(Text const line) {
    if (line.size() != 65 or not line.ends_with('\n')) return std::nullopt;
    auto const id = line.substr(0, line.size() - 1);
    if (not std::ranges::all_of(id, [](char const c) {
            return (c >= '0' and c <= '9') or (c >= 'a' and c <= 'f');
        })) return std::nullopt;
    return id;
}

Setting setting(Text const value) {
    if (value == "y") return Setting::yes;
    if (value == "m") return Setting::module;
    if (value == "n") return Setting::no;
    return Setting::other;
}

Result<Baseline> parseBaseline(Text const text) {
    if (not cleanText(text)) return std::unexpected{"control character in baseline"};
    Baseline parsed{.lines = {}, .entries = {}, .trailingNewline = text.ends_with('\n')};
    auto lines = Lines{text};
    while (auto const row = lines.next()) {
        auto const index = parsed.lines.size();
        parsed.lines.emplace_back(*row);
        if (row->empty()) continue;
        auto name = Text{};
        auto value = Setting::no;
        if (row->starts_with('#')) {
            constexpr Text suffix{" is not set"};
            if (not row->starts_with("# CONFIG_") or not row->ends_with(suffix)) continue;
            name = row->substr(2, row->size() - 2 - suffix.size());
        } else {
            auto const eq = row->find('=');
            if (eq == Text::npos) return lines.error("invalid Kconfig assignment");
            name = row->substr(0, eq);
            value = setting(row->substr(eq + 1));
        }
        if (not symbolName(name)) return lines.error("invalid Kconfig symbol");
        if (not parsed.entries.emplace(name, Baseline::Entry{index, value}).second)
            return lines.error("duplicate Kconfig symbol");
    }
    return parsed;
}

std::optional<Policy> policy(Text const value) {
    if (value == "auto") return Policy::automatic;
    if (value == "keep") return Policy::keep;
    if (value == "drop") return Policy::drop;
    if (value == "defer") return Policy::defer;
    return std::nullopt;
}

std::optional<unsigned> scopeId(Text const field) {
    auto const id = number<unsigned>(field);
    if (not id or *id == 0 or *id > kMaxId) return std::nullopt;
    return id;
}

std::string normalizedModule(Text const name) {
    auto normalized = std::string{name};
    std::ranges::replace(normalized, '-', '_');
    return normalized;
}

bool recordOwner(Campaign &campaign, Text const symbol, ScopeOwner owner) {
    auto &record = campaign.owners[std::string{symbol}];
    if (record.policy) return record.module == owner.module and record.policy == owner.policy;
    record.module = std::move(owner.module);
    record.policy = owner.policy;
    return true;
}

Result<void> parseLegacyScope(Campaign &campaign, Lines lines) {
    auto sources = std::set<Text>{};
    auto moduleOwners = std::map<std::string, Text>{};
    auto indexed = std::map<unsigned, Unit>{};
    while (auto const row = lines.next()) {
        if (row->empty() or row->starts_with('#')) continue;
        auto const columns = fields<5>(*row);
        if (not columns) return lines.error("expected five tab-separated fields");
        auto const &[idText, symbol, module, rule, source] = *columns;
        auto const id = scopeId(idText);
        auto const action = policy(rule);
        if (not id) return lines.error("ID outside 1..65535");
        if (not action or not symbolName(symbol) or not moduleName(module) or not cleanPath(source, ".c"))
            return lines.error("invalid symbol, module, policy or C source path");
        if (not sources.emplace(source).second) return lines.error("duplicate source path");
        if (not recordOwner(campaign, symbol, {.module = std::string{module}, .policy = *action}))
            return lines.error("conflicting module or policy for one symbol");
        if (module != "-" and moduleOwners.try_emplace(normalizedModule(module), symbol).first->second != symbol)
            return lines.error("module name belongs to multiple symbols");
        auto unit = Unit{.owners = {std::string{symbol}}};
        if (not indexed.emplace(*id, std::move(unit)).second) return lines.error("duplicate ID");
    }
    if (indexed.empty() or indexed.rbegin()->first != indexed.size())
        return std::unexpected{"expected nonempty, dense IDs starting at 1"};
    campaign.units.reserve(indexed.size());
    for (auto &[id, unit] : indexed) campaign.units.push_back(std::move(unit));
    return {};
}

struct UnitRecords {
    struct Record {
        std::optional<Text> source;
        std::set<Text> owners;
    };
    std::map<unsigned, Record> indexed;
    std::set<Text> objects;
};

Result<void> parseUnitRecord(UnitRecords &records, Text const row) {
    auto const columns = fields<4>(row);
    if (not columns) return std::unexpected{"expected unit ID, object and source"};
    auto const &[tag, idText, object, source] = *columns;
    auto const id = scopeId(idText);
    if (not id) return std::unexpected{"ID outside 1..65535"};
    if (not cleanPath(object, ".o") or (source != "-" and not cleanPath(source, ".c")))
        return std::unexpected{"invalid object or C source path"};
    auto &record = records.indexed[*id];
    if (record.source) return std::unexpected{"duplicate unit ID"};
    if (not records.objects.emplace(object).second) return std::unexpected{"duplicate object path"};
    record.source = source;
    return {};
}

Result<void> parseOwnerRecord(Campaign &campaign, UnitRecords &records, Text const row) {
    auto const columns = fields<5>(row);
    if (not columns) return std::unexpected{"expected owner unit ID, symbol, module and policy"};
    auto const &[tag, idText, symbol, module, rule] = *columns;
    auto const id = scopeId(idText);
    auto const action = policy(rule);
    if (not id) return std::unexpected{"ID outside 1..65535"};
    if (not action or not symbolName(symbol) or not moduleName(module))
        return std::unexpected{"invalid symbol, module or policy"};
    if (not recordOwner(campaign, symbol, {.module = std::string{module}, .policy = *action}))
        return std::unexpected{"conflicting module or policy for one symbol"};
    if (not records.indexed[*id].owners.emplace(symbol).second)
        return std::unexpected{"duplicate unit and owner pair"};
    return {};
}

Result<void> parseScopeRecord(Campaign &campaign, UnitRecords &records, Text const row) {
    if (row.starts_with("unit\t")) return parseUnitRecord(records, row);
    if (row.starts_with("owner\t")) return parseOwnerRecord(campaign, records, row);
    if (row.starts_with("incomplete\t")) {
        auto const symbol = row.substr(Text{"incomplete\t"}.size());
        if (not symbolName(symbol)) return std::unexpected{"invalid incomplete symbol"};
        auto &owner = campaign.owners[std::string{symbol}];
        if (owner.incomplete) return std::unexpected{"duplicate incomplete symbol"};
        owner.incomplete = true;
        return {};
    }
    return std::unexpected{"expected unit, owner or incomplete record"};
}

void vetoSharedModules(Campaign &campaign) {
    auto moduleOwners = std::map<std::string, ScopeOwner *>{};
    for (auto &[symbol, owner] : campaign.owners) {
        if (not owner.policy or owner.module == "-") continue;
        auto const [first, unique] = moduleOwners.try_emplace(normalizedModule(owner.module), &owner);
        if (not unique) {
            first->second->module = "-";
            owner.module = "-";
        }
    }
    for (auto const &unit : campaign.units) {
        if (unit.owners.size() <= 1) continue;
        for (auto const &symbol : unit.owners) campaign.owners.at(symbol).module = "-";
    }
}

Result<void> parseObjectScope(Campaign &campaign, Lines lines) {
    auto records = UnitRecords{};
    while (auto const row = lines.next()) {
        if (auto const result = parseScopeRecord(campaign, records, *row); not result)
            return lines.error(result.error());
    }
    auto const &indexed = records.indexed;
    if (not indexed.empty() and indexed.rbegin()->first != indexed.size())
        return std::unexpected{"expected dense IDs starting at 1"};
    campaign.units.reserve(indexed.size());
    for (auto const &[id, record] : indexed) {
        if (not record.source) return std::unexpected{"owner references missing unit " + std::to_string(id)};
        if (record.owners.empty()) return std::unexpected{"unit has no owner: " + std::to_string(id)};
        auto unit = Unit{.owners = {}, .observable = *record.source != "-"};
        unit.owners.reserve(record.owners.size());
        for (auto const symbol : record.owners) unit.owners.emplace_back(symbol);
        campaign.units.push_back(std::move(unit));
    }
    vetoSharedModules(campaign);
    return {};
}

Result<void> parseScope(Campaign &campaign, Text const text) {
    if (not cleanText(text)) return std::unexpected{"control character in scope"};
    auto lines = Lines{text};
    if (lines.next() == "KCFG-SCOPE\t2") return parseObjectScope(campaign, std::move(lines));
    return parseLegacyScope(campaign, Lines{text});
}

std::optional<std::size_t> indexOf(Text const field, std::size_t const size) {
    auto const id = number<unsigned>(field);
    if (not id or *id == 0 or *id > size) return std::nullopt;
    return *id - 1;
}

Result<void> addCoverage(std::vector<Unit> &units, Text const text) {
    auto seen = std::vector<bool>(units.size());
    auto lines = Lines{text};
    while (auto const row = lines.next()) {
        auto const columns = fields<2>(*row);
        if (not columns) return lines.error("expected ID and site count");
        auto const index = indexOf((*columns)[0], units.size());
        auto const sites = number<std::uint64_t>((*columns)[1]);
        if (not index or not sites) return lines.error("invalid ID or site count");
        if (seen[*index]) return lines.error("duplicate coverage ID");
        seen[*index] = true;
        auto &unit = units[*index];
        unit.covered = unit.observable and *sites > 0;
    }
    return {};
}

std::optional<bool> bit(Text const value) {
    if (value == "0") return false;
    if (value == "1") return true;
    return std::nullopt;
}

Text configValue(Baseline const &config, std::string const &name) {
    auto const it = config.entries.find(name);
    if (it == config.entries.end()) return "n";
    if (it->second.value != Setting::other) return settingText(it->second.value);
    auto const line = Text{config.lines[it->second.line]};
    return line.substr(line.find('=') + 1);
}

} // namespace

Result<void> compareConfigValues(Text const requested, Text const effective) {
    auto const want = parseBaseline(requested), got = parseBaseline(effective);
    if (not want) return std::unexpected{"requested.config: " + want.error()};
    if (not got) return std::unexpected{"normalized .config: " + got.error()};
    std::string first;
    std::size_t differences{};
    auto compare = [&](std::string const &name) {
        auto const before = configValue(*want, name), after = configValue(*got, name);
        if (before != after and ++differences == 1)
            first = name + ": " + std::string{before} + " -> " + std::string{after};
    };
    for (auto const &[name, _] : want->entries) compare(name);
    for (auto const &[name, _] : got->entries) if (not want->entries.contains(name)) compare(name);
    if (differences > 1) first += " (+" + std::to_string(differences - 1) + " more)";
    if (differences) return std::unexpected{std::move(first)};
    return {};
}

Result<Opinions> parseOpinions(Text const text) {
    Opinions opinions;
    auto lines = Lines{text};
    while (auto row = lines.next()) {
        auto const first = row->find_first_not_of(" \t\r");
        if (first == Text::npos) continue;
        auto const line = row->substr(first, row->find_last_not_of(" \t\r") - first + 1);
        Text name;
        auto value = Setting::no;
        if (line.starts_with("# CONFIG_") and line.ends_with(" is not set")) {
            name = line.substr(2, line.size() - 2 - Text{" is not set"}.size());
        } else if (line.starts_with('#')) continue;
        else {
            auto const eq = line.find('=');
            if (eq == Text::npos) return lines.error("expected CONFIG_NAME=y/m/n");
            name = line.substr(0, eq);
            value = setting(line.substr(eq + 1));
        }
        if (not symbolName(name) or value == Setting::other)
            return lines.error("expected CONFIG_NAME=y/m/n");
        if (not opinions.emplace(name, value).second)
            return lines.error("duplicate opinion for " + std::string{name});
    }
    return opinions;
}

Result<Campaign> parseCampaign(CampaignText const &inputs) {
    auto const id = parseCampaignId(inputs.id);
    if (not id) return std::unexpected{"campaign.id: expected 64 lowercase hexadecimal digits and LF"};
    auto baseline = parseBaseline(inputs.baseline);
    if (not baseline) return std::unexpected{"baseline.config: " + baseline.error()};
    if (baseline->entries.empty()) return std::unexpected{"baseline.config: no Kconfig entries"};
    auto campaign = Campaign{.id = std::string{*id}, .baseline = std::move(*baseline), .units = {}, .owners = {}};
    if (auto const scope = parseScope(campaign, inputs.scope); not scope)
        return std::unexpected{"scope.tsv: " + scope.error()};
    if (auto const coverage = addCoverage(campaign.units, inputs.coverage); not coverage)
        return std::unexpected{"coverage.tsv: " + coverage.error()};
    return campaign;
}

Result<std::vector<Hits>> parseTrace(Text const trace, Campaign const &campaign) {
    if (not trace.ends_with('\n')) return std::unexpected{"truncated trace: missing final LF"};
    auto lines = Lines{trace};
    if (lines.next() != "KCFG-TRACE\t1\t" + campaign.id)
        return std::unexpected{"wrong trace version or campaign ID"};
    auto const count = campaign.units.size();
    auto seen = std::vector<bool>(count);
    auto result = std::vector<Hits>(count);
    for (std::size_t n{}; n < count; ++n) {
        auto const row = lines.next();
        if (not row) return std::unexpected{"missing trace rows"};
        auto const columns = fields<4>(*row);
        if (not columns) return lines.error("expected ID and three hit flags");
        auto const index = indexOf((*columns)[0], count);
        auto const boot = bit((*columns)[1]);
        auto const work = bit((*columns)[2]);
        auto const init = bit((*columns)[3]);
        if (not index or not boot or not work or not init) return lines.error("invalid ID or flag");
        if (seen[*index]) return lines.error("duplicate trace ID");
        seen[*index] = true;
        result[*index] = {.boot = *boot, .workload = *work, .init = *init};
    }
    if (lines.next() != "END\t" + std::to_string(count) or lines.next().has_value())
        return std::unexpected{"invalid trace footer, row count or trailing data"};
    return result;
}

} // namespace kcfg
