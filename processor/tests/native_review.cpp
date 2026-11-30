#include "NativeReview.h"

#include <algorithm>
#include <iostream>
#include <stdexcept>
#include <utility>

namespace {
using namespace kcfg;

void require(bool condition, char const *why) {
    if (not condition) throw std::runtime_error{why};
}

template<class T>
T checked(Result<T> value) {
    if (not value) throw std::runtime_error{value.error()};
    return *std::move(value);
}

NativeRow const &row(NativeReview const &review, std::string_view symbol) {
    auto const rows = review.rows();
    auto const it = std::ranges::find(rows, symbol, &NativeRow::symbol);
    if (it == rows.end()) throw std::runtime_error{"missing row: " + std::string{symbol}};
    return *it;
}

void exercise() {
    auto const graph = checked(parseGraph("KCFG-GRAPH\t1\nsymbol\tCONFIG_USED\ttristate\nsymbol\tCONFIG_BASE\tbool\n"
        "symbol\tCONFIG_DEFAULT\tbool\nsymbol\tCONFIG_LOCK\ttristate\nsymbol\tCONFIG_ABSENT\tbool\n"
        "depends\tCONFIG_USED\tCONFIG_BASE\n"));
    auto const original = std::string{"# analysis\nCONFIG_USED=y\n# CONFIG_BASE is not set\nCONFIG_LOCK=m\n"
                                      "CONFIG_SIZE=16\nCONFIG_NAME=\"n\""};
    auto const report = std::string{kReportHeader} + "\nCONFIG_USED\ty\ty\t1\t1\t0\t2\t3\tincomplete instrumentation coverage\n"
                        "CONFIG_LOCK\tm\tm\t0\t0\t1\t1\t1\tlocked by forced opinion\n";
    NativeReviewInputs inputs{.analysis = original, .submitted = original,
        .effective = "# CONFIG_USED is not set\nCONFIG_LOCK=y\nCONFIG_SIZE=4\nCONFIG_DEFAULT=y\nCONFIG_NEW_TEXT=\"ok\"\n",
        .report = report, .overrides = "CONFIG_LOCK\tm\tforced\n"};
    auto first = checked(openNativeReview(inputs, *graph));
    require(first->rows().front().symbol == "CONFIG_USED" and first->differenceCount() == 6,
            "ordinary use lost by native config comes first even though analysis did not change it");
    auto const &used = row(*first, "CONFIG_USED");
    require(used.analysis == "y" and used.submitted == "y" and used.effective == "n" and used.different and
            used.evidence.hits.boot and used.evidence.hits.workload and not used.evidence.hits.init and
            used.evidence.covered == 2 and used.evidence.total == 3 and used.evidence.incomplete,
            "the saved evidence explains a lost feature without requiring full coverage");
    require(row(*first, "CONFIG_LOCK").authority == "forced" and not first->set("CONFIG_LOCK", Setting::yes),
            "forced request remains locked even if native Kconfig changes its effective value");
    require(row(*first, "CONFIG_NAME").effective == "absent" and row(*first, "CONFIG_NEW_TEXT").analysis == "absent" and
            row(*first, "CONFIG_SIZE").effective == "4" and not first->set("CONFIG_SIZE", Setting::no),
            "scalars have exact, read-only values; absence is not n");
    require(not row(*first, "CONFIG_ABSENT").different and row(*first, "CONFIG_ABSENT").effective == "n" and
            not row(*first, "CONFIG_ABSENT").reported, "unassigned switches are off, not observations of non-use");
    require(not first->set("CONFIG_BASE", Setting::module) and first->pendingCount() == 0, "Boolean cannot be m");
    checked(first->set("CONFIG_BASE", Setting::yes));
    checked(first->set("CONFIG_USED", Setting::module));
    checked(first->set("CONFIG_USED", std::nullopt));
    checked(first->set("CONFIG_DEFAULT", Setting::no));
    require(first->pendingCount() == 2 and first->differenceCount() == 6, "edits do not predict native results");
    auto const submitted = first->nextRequest();
    require(submitted == "# analysis\nCONFIG_USED=y\nCONFIG_BASE=y\nCONFIG_LOCK=m\nCONFIG_SIZE=16\nCONFIG_NAME=\"n\"\n# CONFIG_DEFAULT is not set",
            "unrelated requests and scalar assignments survive even when missing from native output");
    inputs.submitted = submitted;
    inputs.effective = "CONFIG_BASE=y\nCONFIG_USED=y\nCONFIG_SIZE=16\nCONFIG_LOCK=y\nCONFIG_NAME=\"n\"\n";
    auto second = checked(openNativeReview(inputs, *graph));
    require(not row(*second, "CONFIG_USED").different and row(*second, "CONFIG_USED").reason == used.reason and
            row(*second, "CONFIG_BASE").analysis == "n" and row(*second, "CONFIG_BASE").submitted == "y" and
            row(*second, "CONFIG_BASE").effective == "y" and second->differenceCount() == 2,
            "each native result is compared to both original analysis and the actual submission");
    require(second->pendingCount() == 0 and second->nextRequest() == submitted,
            "remaining forced or evidence differences do not block the next step");
    inputs.report = "unreadable report\n";
    require(not openNativeReview(inputs, *graph), "report read failures cannot be mistaken for zero evidence");
}
} // namespace

int main() {
    try { exercise(); }
    catch (std::exception const &error) { std::cerr << error.what() << '\n'; return 1; }
}
