#include <kcfg/Session.h>

#include <algorithm>
#include <array>
#include <iostream>
#include <stdexcept>
#include <utility>

namespace {
using namespace kcfg;

void require(bool predicate, char const *message) {
    if (not predicate) throw std::runtime_error{message};
}

template<typename T>
T checked(Result<T> result) {
    if (not result) throw std::runtime_error{result.error()};
    return *std::move(result);
}

void compareNormalizedValues() {
    checked(compareConfigValues("CONFIG_NAME=\"board = one\"\nCONFIG_MOD=m\nCONFIG_OFF=n\n",
                                "# generated\n# CONFIG_OTHER is not set\nCONFIG_MOD=m\nCONFIG_NAME=\"board = one\""));
    checked(compareConfigValues("# CONFIG_OFF is not set\n", "# no configured symbols\n"));
    for (auto const &[before, after, reason] : std::array{
             std::array{"CONFIG_EDIT=m\n", "CONFIG_EDIT=y\n", "CONFIG_EDIT: m -> y"},
             std::array{"CONFIG_TEXT=\"n\"\n", "# comment\n", "CONFIG_TEXT: \"n\" -> n"},
             std::array{"CONFIG_BASE=y\n", "CONFIG_BASE=y\nCONFIG_NEW=123\n", "CONFIG_NEW: n -> 123"},
             std::array{"CONFIG_A=m\nCONFIG_B=14\n", "CONFIG_A=y\nCONFIG_B=15\n", "CONFIG_A: m -> y (+1 more)"}}) {
        auto result = compareConfigValues(before, after);
        require(not result and result.error() == reason, "normalization compares effective switch and scalar values");
    }
}

void exercise() {
    auto const id = std::string(64, '1') + '\n';
    auto const campaign = checked(parseCampaign({.id = id,
        .baseline = "CONFIG_USED=y\nCONFIG_BASE=y\nCONFIG_SPARE=y\n# CONFIG_LOCK is not set\n",
        .scope = "1\tCONFIG_USED\t-\tdrop\tused.c\n2\tCONFIG_BASE\t-\tdrop\tbase.c\n3\tCONFIG_SPARE\t-\tdrop\tspare.c\n",
        .coverage = "1\t2\n2\t1\n3\t1\n"}));
    auto const graph = checked(parseGraph("KCFG-GRAPH\t1\nsymbol\tCONFIG_USED\tbool\nsymbol\tCONFIG_BASE\tbool\n"
        "symbol\tCONFIG_SPARE\tbool\nsymbol\tCONFIG_LOCK\tbool\ndepends\tCONFIG_USED\tCONFIG_BASE\n"));
    std::array hits{Hits{.workload = true}, Hits{}, Hits{}};
    auto const forced = Opinions{{"CONFIG_LOCK", Setting::yes}};
    auto s = checked(openSession(campaign, hits, *graph, forced));
    auto const initial = checked(s->application());
    require(initial.changes == "CONFIG_LOCK\tn\ty\n", "force applies before analysis");
    require(not s->edit("CONFIG_LOCK", Setting::no) and not s->reset("CONFIG_LOCK"), "force forbids edit and reset");
    require(not s->undo() and not s->dirty(), "a rejected operation is not an edit");

    checked(s->analyze());
    auto const analyzed = checked(s->application());
    require(analyzed.changes == "CONFIG_LOCK\tn\ty\nCONFIG_SPARE\ty\tn\n", "analysis preserves the used dependency");
    checked(s->undo());
    require(checked(s->application()).config == initial.config, "analysis is one undo operation");
    checked(s->edit("CONFIG_BASE", Setting::no));
    require(not s->conflicts().empty() and not s->application(), "a conflicting edit cannot be applied");
    auto const draft = s->draftText();
    s->markSaved();
    checked(s->reset("CONFIG_BASE"));
    require(s->dirty() and s->conflicts().empty(), "releasing a manual edit restores the original");
    checked(s->undo());
    require(not s->dirty() and not s->application(), "undo returns to the saved draft, even if it conflicts");

    auto const newForce = Opinions{{"CONFIG_LOCK", Setting::yes}, {"CONFIG_BASE", Setting::yes}};
    auto fresh = checked(openSession(campaign, hits, *graph, newForce));
    checked(fresh->restoreDraft(draft));
    require(fresh->conflicts().empty() and not fresh->dirty(), "new locks take priority over saved manual edits");
    auto const result = checked(fresh->application());
    require(result.overrides == "CONFIG_BASE\ty\tforced\nCONFIG_LOCK\ty\tforced\n", "even unchanged forced values are recorded");
    require(result.changes == initial.changes and not fresh->undo(), "previous edits cannot undo the new force input");
    require(not fresh->restoreDraft("KCFG-DRAFT\t1\twrong\nanalysis=on\n"), "a draft belongs to its original campaign");
}

Row const &row(Session const &session, std::string_view const symbol) {
    auto const &rows = session.rows();
    auto const found = std::ranges::find(rows, symbol, &Row::symbol);
    require(found != rows.end(), "missing session row");
    return *found;
}

void sharedScope() {
    auto const id = std::string(64, '2');
    auto const campaign = checked(parseCampaign({.id = id + '\n',
        .baseline = "CONFIG_MODULES=y\nCONFIG_A=y\nCONFIG_B=y\nCONFIG_DIRECT=y\nCONFIG_X=y\nCONFIG_Y=y\n",
        .scope = "KCFG-SCOPE\t2\n"
                 "owner\t2\tCONFIG_A\ta\tauto\n"
                 "unit\t1\tdrivers/shared.o\tdrivers/same.c\n"
                 "unit\t2\tdrivers/variant.o\tdrivers/same.c\n"
                 "unit\t3\tdrivers/direct.o\tdrivers/direct.c\n"
                 "unit\t4\tdrivers/x.o\tdrivers/x.c\n"
                 "unit\t5\tdrivers/y.o\tdrivers/y.c\n"
                 "owner\t1\tCONFIG_A\ta\tauto\nowner\t1\tCONFIG_B\tb\tdefer\n"
                 "owner\t3\tCONFIG_DIRECT\tdirect\tdefer\n"
                 "owner\t4\tCONFIG_X\tsame-name\tdefer\nowner\t5\tCONFIG_Y\tsame_name\tdefer\n",
        .coverage = "1\t2\n2\t1\n3\t1\n4\t1\n5\t1\n"}));
    auto const graph = checked(parseGraph("KCFG-GRAPH\t1\nmodules\tCONFIG_MODULES\nsymbol\tCONFIG_MODULES\tbool\n"
        "symbol\tCONFIG_A\ttristate\nsymbol\tCONFIG_B\ttristate\nsymbol\tCONFIG_DIRECT\ttristate\n"
        "symbol\tCONFIG_X\ttristate\nsymbol\tCONFIG_Y\ttristate\n"));
    auto const trace = "KCFG-TRACE\t1\t" + id + "\n1\t0\t1\t0\n2\t0\t0\t1\n3\t0\t0\t0\n"
        "4\t0\t0\t0\n5\t0\t0\t0\nEND\t5\n";
    auto const hits = checked(parseTrace(trace, campaign));
    auto const session = checked(openSession(campaign, hits, *graph, {}));
    checked(session->analyze());
    auto const &a = row(*session, "CONFIG_A").evidence;
    auto const &b = row(*session, "CONFIG_B").evidence;
    require(a.covered == 2 and a.total == 2 and a.hits.workload and a.hits.init,
            "distinct objects from one source each contribute evidence");
    require(b.covered == 1 and b.total == 1 and b.hits.workload and not b.hits.init,
            "shared object contributes its evidence once to each owner");
    auto const result = checked(session->application());
    require(result.changes == "CONFIG_DIRECT\ty\tm\n" and result.lateModules == "direct\n",
            "only the independently owned, uniquely named module may be deferred");
}

void incompleteScope() {
    auto const id = std::string(64, '3');
    auto const campaign = checked(parseCampaign({.id = id + '\n',
        .baseline = "CONFIG_MODULES=y\nCONFIG_PARTIAL=y\nCONFIG_QUIET=y\nCONFIG_EMPTY=y\nCONFIG_ASM=y\nCONFIG_MISSING=y\n",
        .scope = "KCFG-SCOPE\t2\nincomplete\tCONFIG_EMPTY\nincomplete\tCONFIG_PARTIAL\n"
                 "unit\t1\tpartial.o\tpartial.c\nowner\t1\tCONFIG_PARTIAL\tpartial\tdefer\n"
                 "unit\t2\tquiet.o\tquiet.c\nowner\t2\tCONFIG_QUIET\t-\tdrop\nincomplete\tCONFIG_QUIET\n"
                 "unit\t3\tarch/start.o\t-\nowner\t3\tCONFIG_ASM\t-\tdrop\n"
                 "unit\t4\tmissing.o\tmissing.c\nowner\t4\tCONFIG_MISSING\t-\tdrop\n",
        .coverage = "1\t1\n2\t1\n3\t1\n"}));
    auto const graph = checked(parseGraph("KCFG-GRAPH\t1\nmodules\tCONFIG_MODULES\nsymbol\tCONFIG_MODULES\tbool\n"
        "symbol\tCONFIG_PARTIAL\ttristate\nsymbol\tCONFIG_QUIET\tbool\nsymbol\tCONFIG_EMPTY\tbool\n"
        "symbol\tCONFIG_ASM\tbool\nsymbol\tCONFIG_MISSING\tbool\n"));
    auto const trace = "KCFG-TRACE\t1\t" + id + "\n1\t0\t1\t0\n2\t0\t0\t0\n3\t0\t0\t0\n4\t0\t0\t0\nEND\t4\n";
    auto const hits = checked(parseTrace(trace, campaign));
    auto const session = checked(openSession(campaign, hits, *graph, {}));
    checked(session->analyze());
    auto const result = checked(session->application());
    require(result.changes.empty() and result.lateModules.empty(), "incomplete coverage vetoes automatic removal and deferral");
    require(result.report.contains("CONFIG_PARTIAL\ty\ty\t0\t1\t0\t1\t1\tincomplete instrumentation coverage\n"),
            "incomplete ownership keeps measured coverage and positive use visible");
    require(result.report.contains("CONFIG_EMPTY\ty\ty\t0\t0\t0\t0\t0\tincomplete instrumentation coverage\n"),
            "incomplete group without units remains visible in the report");
    require(row(*session, "CONFIG_ASM").evidence.covered == 0 and row(*session, "CONFIG_MISSING").evidence.covered == 0,
            "unobservable units and missing coverage counts provide no coverage");
    checked(session->edit("CONFIG_PARTIAL", Setting::no));
    auto const edited = checked(session->application());
    require(edited.changes == "CONFIG_PARTIAL\ty\tn\n" and edited.report.contains("overrides recorded use"),
            "explicit manual removal overrides incomplete coverage without hiding use");
}

void validateScopes() {
    auto const id = std::string(64, '4');
    auto const empty = checked(parseCampaign({.id = id + '\n', .baseline = "CONFIG_A=y\n",
        .scope = "KCFG-SCOPE\t2\n", .coverage = ""}));
    require(checked(parseTrace("KCFG-TRACE\t1\t" + id + "\nEND\t0\n", empty)).empty(),
            "empty versioned scope has a header and no trace rows");
    auto const valid = std::string{"unit\t1\ta.o\ta.c\nowner\t1\tCONFIG_A\ta\tdrop\n"};
    for (auto const &body : std::array{
             std::string{"unit\t2\ta.o\ta.c\nowner\t2\tCONFIG_A\ta\tdrop\n"},
             std::string{"unit\t65536\ta.o\ta.c\n"}, std::string{"unit\t0\ta.o\ta.c\n"},
             std::string{"unit\t1\t../a.o\ta.c\n"}, std::string{"unit\t1\ta.o\tdrivers//a.c\n"},
             std::string{"unit\t1\ta.o\ta.S\n"}, std::string{"unit\t1\ta.c\ta.c\n"},
             std::string{"owner\t1\tCONFIG_A\ta\tdrop\n"}, std::string{"unit\t1\ta.o\ta.c\n"},
             valid + "unit\t1\tb.o\tb.c\n", valid + "unit\t2\ta.o\tb.c\n",
             valid + "owner\t1\tCONFIG_A\ta\tdrop\n", valid + "owner\t2\tCONFIG_B\tb\tdrop\n",
             valid + "unit\t2\tb.o\tb.c\nowner\t2\tCONFIG_A\tb\tdrop\n",
             valid + "unit\t2\tb.o\tb.c\nowner\t2\tCONFIG_A\ta\tkeep\n",
             valid + "incomplete\tCONFIG_A\textra\n", valid + "incomplete\tA\n",
             valid + "incomplete\tCONFIG_A\nincomplete\tCONFIG_A\n"}) {
        auto const scope = "KCFG-SCOPE\t2\n" + body;
        require(not parseCampaign({.id = id + '\n', .baseline = "CONFIG_A=y\n", .scope = scope,
                    .coverage = ""}), "malformed versioned scope accepted");
    }
    for (auto const scope : {"# no units\n", "1\tCONFIG_A\t-\tdrop\ta.c\n2\tCONFIG_B\t-\tdrop\ta.c\n",
                             "1\tCONFIG_A\tsame-name\tdrop\ta.c\n2\tCONFIG_B\tsame_name\tdrop\tb.c\n"}) {
        require(not parseCampaign({.id = id + '\n', .baseline = "CONFIG_A=y\n", .scope = scope,
                    .coverage = ""}), "malformed legacy scope accepted");
    }
}
} // namespace

int main() {
    try {
        compareNormalizedValues();
        exercise();
        sharedScope();
        incompleteScope();
        validateScopes();
    } catch (std::exception const &error) { std::cerr << error.what() << '\n'; return 1; }
    return 0;
}
