#include "NativeReview.h"
#include "ConfigFile.h"
#include "TextInput.h"

#include <algorithm>
#include <utility>

namespace kcfg {
namespace {

using RowMap = std::map<std::string, NativeRow, std::less<>>;

Result<void> addEvidence(RowMap &rows, std::string_view text) {
    auto lines = input::Lines{text};
    if (lines.next() != kReportHeader) return std::unexpected{"expected saved analysis report header"};
    while (auto line = lines.next()) {
        auto const f = input::fields<9>(*line);
        if (not f or not input::symbolName((*f)[0])) return lines.error("expected an analysis report row");
        auto const &[symbol, before, requested, boot, workload, init, covered, total, reason] = *f;
        auto const b = input::bit(boot), w = input::bit(workload), i = input::bit(init);
        auto const c = input::number<std::size_t>(covered), t = input::number<std::size_t>(total);
        if (not b or not w or not i or not c or not t or *c > *t or not input::cleanText(reason))
            return lines.error("invalid saved evidence");
        auto &row = rows.try_emplace(std::string{symbol}).first->second;
        if (row.reported) return lines.error("duplicate report row");
        row.reported = true;
        row.evidence = {.hits = {.boot = *b, .workload = *w, .init = *i}, .covered = *c, .total = *t,
                        .incomplete = *c < *t or reason == "incomplete instrumentation coverage"};
        row.reason = reason;
    }
    return {};
}

Result<void> addAuthorities(RowMap &rows, std::string_view text) {
    auto lines = input::Lines{text};
    while (auto line = lines.next()) {
        auto const f = input::fields<3>(*line);
        if (not f or not input::symbolName((*f)[0])) return lines.error("expected a saved opinion");
        auto const &[symbol, value, authority] = *f;
        if (input::setting(value) == Setting::other or (authority != "forced" and authority != "manual"))
            return lines.error("invalid saved opinion");
        auto &row = rows.try_emplace(std::string{symbol}).first->second;
        if (not row.authority.empty()) return lines.error("duplicate saved opinion");
        row.authority = authority;
    }
    return {};
}

int priority(NativeRow const &row) {
    if (not row.different) return 4;
    if ((row.evidence.hits.boot or row.evidence.hits.workload) and
        ((row.analysis == "y" and (row.effective == "m" or row.effective == "n")) or
         (row.analysis == "m" and row.effective == "n"))) return 0;
    if (not row.authority.empty()) return 1;
    if (row.reported) return 2;
    return 3;
}

struct NativeReviewImpl final : NativeReview {
    NativeReviewImpl(Baseline request_, std::vector<NativeRow> table_)
        : request{std::move(request_)}, table{std::move(table_)} {
        std::ranges::stable_sort(table, {}, priority);
        for (std::size_t i{}; i < table.size(); ++i) {
            positions.emplace(table[i].symbol, i);
            if (table[i].different) ++differences;
        }
    }

    std::span<NativeRow const> rows() const override { return table; }
    std::size_t differenceCount() const override { return differences; }
    std::size_t pendingCount() const override { return pending; }

    Result<void> set(std::string const &symbol, std::optional<Setting> value) override {
        auto const it = positions.find(symbol);
        if (it == positions.end()) return std::unexpected{symbol + ": unknown option"};
        auto &row = table[it->second];
        if (row.authority == "forced") return std::unexpected{symbol + ": locked by forced opinion"};
        if (not row.editable) return std::unexpected{symbol + ": read-only"};
        if (value == Setting::module and not row.tristate) return std::unexpected{symbol + ": boolean option cannot be m"};
        if (value and *value != Setting::yes and *value != Setting::module and *value != Setting::no)
            return std::unexpected{symbol + ": expected y, m or n"};
        // An explicit n can override a native default even if the previous request omitted this switch.
        if (value and assignedValue(request, symbol) == settingText(*value)) value.reset();
        if (row.pending) --pending;
        row.pending = value;
        if (row.pending) ++pending;
        return {};
    }

    std::string nextRequest() const override {
        Opinions edits;
        for (auto const &row : table) if (row.pending) edits.emplace(row.symbol, *row.pending);
        return renderConfig(request, edits);
    }

private:
    Baseline request;
    std::vector<NativeRow> table;
    std::map<std::string, std::size_t> positions;
    std::size_t differences{}, pending{};
};

} // namespace

Result<std::unique_ptr<NativeReview>> openNativeReview(NativeReviewInputs const &inputs, DependencyGraph const &graph) {
    auto analysis = parseConfig(inputs.analysis), submitted = parseConfig(inputs.submitted), effective = parseConfig(inputs.effective);
    if (not analysis) return std::unexpected{"analysis request: " + analysis.error()};
    if (not submitted) return std::unexpected{"submitted request: " + submitted.error()};
    if (not effective) return std::unexpected{"effective configuration: " + effective.error()};
    RowMap indexed;
    if (auto ok = addEvidence(indexed, inputs.report); not ok) return std::unexpected{"report.tsv: " + ok.error()};
    if (auto ok = addAuthorities(indexed, inputs.overrides); not ok) return std::unexpected{"overrides.tsv: " + ok.error()};
    for (auto const *config : {&*analysis, &*submitted, &*effective})
        for (auto const &[name, _] : config->entries) indexed.try_emplace(name);
    auto const &switches = graph.symbols();
    for (auto const &[name, _] : switches) indexed.try_emplace(name);

    std::vector<NativeRow> rows;
    rows.reserve(indexed.size());
    for (auto &[name, row] : indexed) {
        auto const a = assignedValue(*analysis, name), s = assignedValue(*submitted, name), e = assignedValue(*effective, name);
        auto const declaration = switches.find(name);
        bool const scalar = std::ranges::any_of(std::array{a, s, e}, [](auto val) { return val and input::setting(*val) == Setting::other; });
        auto const missing = not scalar and (declaration != switches.end() or a or s or e) ? "n" : "absent";
        row.symbol = name;
        row.analysis = a.value_or(missing);
        row.submitted = s.value_or(missing);
        row.effective = e.value_or(missing);
        row.different = row.effective != row.analysis or row.effective != row.submitted;
        row.editable = not scalar and declaration != switches.end() and row.authority != "forced";
        row.tristate = declaration != switches.end() and declaration->second.tristate;
        rows.push_back(std::move(row));
    }
    return std::make_unique<NativeReviewImpl>(std::move(*submitted), std::move(rows));
}

} // namespace kcfg
