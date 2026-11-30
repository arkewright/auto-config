#include "ConfigFile.h"
#include "TextInput.h"

#include <utility>

namespace kcfg {

Result<Baseline> parseConfig(std::string_view const text) {
    if (not input::cleanText(text)) return std::unexpected{"control character in configuration"};
    Baseline parsed{.lines = {}, .entries = {}, .trailingNewline = text.ends_with('\n')};
    auto lines = input::Lines{text};
    while (auto const row = lines.next()) {
        auto const index = parsed.lines.size();
        parsed.lines.emplace_back(*row);
        if (row->empty()) continue;
        std::string_view name;
        auto value = Setting::no;
        if (row->starts_with('#')) {
            constexpr std::string_view suffix{" is not set"};
            if (not row->starts_with("# CONFIG_") or not row->ends_with(suffix)) continue;
            name = row->substr(2, row->size() - 2 - suffix.size());
        } else {
            auto const eq = row->find('=');
            if (eq == row->npos) return lines.error("invalid Kconfig assignment");
            name = row->substr(0, eq);
            value = input::setting(row->substr(eq + 1));
        }
        if (not input::symbolName(name)) return lines.error("invalid Kconfig symbol");
        if (not parsed.entries.emplace(name, Baseline::Entry{index, value}).second)
            return lines.error("duplicate Kconfig symbol");
    }
    return parsed;
}

std::optional<std::string_view> assignedValue(Baseline const &config, std::string const &name) {
    auto const it = config.entries.find(name);
    if (it == config.entries.end()) return std::nullopt;
    if (it->second.value != Setting::other) return settingText(it->second.value);
    auto const line = std::string_view{config.lines[it->second.line]};
    return line.substr(line.find('=') + 1);
}

std::string renderConfig(Baseline const &config, Opinions const &edits) {
    auto lines = config.lines;
    for (auto const &[name, value] : edits) {
        auto line = value == Setting::no ? "# " + name + " is not set" : name + "=" + std::string{settingText(value)};
        auto const it = config.entries.find(name);
        if (it == config.entries.end()) lines.push_back(std::move(line));
        else lines[it->second.line] = std::move(line);
    }
    std::string text;
    for (std::size_t i{}; i < lines.size(); ++i) {
        text += lines[i];
        if (i + 1 < lines.size() or config.trailingNewline) text += '\n';
    }
    return text;
}

Result<void> compareConfigValues(std::string_view const requested, std::string_view const effective) {
    auto const want = parseConfig(requested), got = parseConfig(effective);
    if (not want) return std::unexpected{"requested.config: " + want.error()};
    if (not got) return std::unexpected{"normalized .config: " + got.error()};
    std::string first;
    std::size_t differences{};
    auto compare = [&](std::string const &name) {
        auto const before = assignedValue(*want, name).value_or("n"), after = assignedValue(*got, name).value_or("n");
        if (before != after and ++differences == 1)
            first = name + ": " + std::string{before} + " -> " + std::string{after};
    };
    for (auto const &[name, _] : want->entries) compare(name);
    for (auto const &[name, _] : got->entries) if (not want->entries.contains(name)) compare(name);
    if (differences > 1) first += " (+" + std::to_string(differences - 1) + " more)";
    if (differences) return std::unexpected{std::move(first)};
    return {};
}

} // namespace kcfg
