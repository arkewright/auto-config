#include "Boundary.h"
#include "NativeReview.h"

#include <unistd.h>

#include <iostream>

namespace {

using Path = std::filesystem::path;
constexpr std::string_view kUsage{
    "kcfg-plan CAMPAIGN_DIR TRACE OUTPUT_NEW_DIR [--also TRACE]... [--graph FILE] [--force FILE] [--batch]\n"
    "          [--check-normalization] [--kbuild MAKE_ARG...]\n"
    "kcfg-plan --review PLAN SUBMITTED_CONFIG EFFECTIVE_CONFIG NEW_REQUEST --graph GRAPH\n"
    "Review exits with 0 to build, 2 to close, or 3 to rerun olddefconfig; writes NEW_REQUEST only for staged edits.\n"
    "Default: open the editor; --batch analyzes and applies without using editor settings or drafts.\n"
    "--check-normalization compares a temporary olddefconfig before Apply (default: off).\n"
    "--kbuild supplies make arguments for that check, e.g. --kbuild -C /src/linux ARCH=riscv LLVM=1.\n"
    "The graph defaults to CAMPAIGN_DIR/dependencies.tsv. Editor files use OUTPUT_NEW_DIR.draft and .settings."};

struct Arguments {
    Path campaign;
    Path output;
    std::vector<Path> traces;
    std::optional<Path> graph;
    std::optional<Path> force;
    bool batch{}, checkNormalization{};
    std::vector<std::string> kbuild;
};

kcfg::Result<Arguments> arguments(std::span<char const *const> const args) {
    if (args.size() < 4) return std::unexpected{std::string{kUsage}};
    auto parsed = Arguments{.campaign = args[1], .output = args[3], .traces = {args[2]}, .graph = {}, .force = {}, .kbuild = {}};
    for (std::size_t i{4}; i < args.size(); ++i) {
        auto const flag = std::string_view{args[i]};
        if (flag == "--batch" and not parsed.batch) parsed.batch = true;
        else if (flag == "--check-normalization" and not parsed.checkNormalization) parsed.checkNormalization = true;
        else if (flag == "--kbuild" and i + 1 < args.size()) {
            for (auto const arg : args.subspan(i + 1)) parsed.kbuild.emplace_back(arg);
            break;
        }
        else if (i + 1 < args.size() and flag == "--also") parsed.traces.emplace_back(args[++i]);
        else if (i + 1 < args.size() and flag == "--force" and not parsed.force) parsed.force = args[++i];
        else if (i + 1 < args.size() and flag == "--graph" and not parsed.graph) parsed.graph = args[++i];
        else return std::unexpected{std::string{kUsage}};
    }
    while (parsed.output.has_relative_path() and parsed.output.filename().empty()) parsed.output = parsed.output.parent_path();
    return parsed;
}

kcfg::Result<int> run(Arguments const &args) {
    if (not args.batch and (not ::isatty(STDIN_FILENO) or not ::isatty(STDOUT_FILENO)))
        return std::unexpected{"editor requires an interactive terminal; use --batch for automatic analysis"};
    auto const campaign = kcfg::readCampaign(args.campaign);
    if (not campaign) return std::unexpected{campaign.error()};
    auto const runs = kcfg::readRuns(*campaign, args.traces);
    if (not runs) return std::unexpected{runs.error()};
    auto const graph = kcfg::readGraph(args.graph.value_or(args.campaign / "dependencies.tsv"));
    if (not graph) return std::unexpected{graph.error()};
    auto opinions = args.force ? kcfg::readOpinions(*args.force) : kcfg::Result<kcfg::Opinions>{kcfg::Opinions{}};
    if (not opinions) return std::unexpected{opinions.error()};
    auto opened = kcfg::openSession(*campaign, *runs, **graph, std::move(*opinions));
    if (not opened) return std::unexpected{opened.error()};
    auto &session = **opened;
    kcfg::EditorSettings settings{.checkNormalization = args.checkNormalization};
    auto apply = [&]() -> kcfg::Result<void> {
        auto const bundle = session.application();
        if (not bundle) return std::unexpected{bundle.error()};
        if (settings.checkNormalization) {
            if (auto checked = kcfg::checkNormalization(bundle->config, args.kbuild); not checked) return checked;
        }
        return kcfg::publishNew(args.output, *bundle);
    };
    if (args.batch) {
        if (auto ok = session.analyze(); not ok) return std::unexpected{ok.error()};
        if (auto ok = apply(); not ok) return std::unexpected{ok.error()};
    } else {
        auto const draft = Path{args.output}.concat(".draft");
        if (auto ok = kcfg::loadDraft(draft, session); not ok) return std::unexpected{ok.error()};
        auto const preferences = Path{args.output}.concat(".settings");
        auto const saved = kcfg::readSettings(preferences);
        if (not saved) return std::unexpected{saved.error()};
        settings = *saved;
        settings.checkNormalization = settings.checkNormalization or args.checkNormalization;
        if (not kcfg::editConfiguration(session, settings, {.save = [&] { return kcfg::saveDraft(draft, session); },
                .apply = apply, .saveSettings = [&](kcfg::EditorSettings next) { return kcfg::saveSettings(preferences, next); }})) {
            std::cout << "No candidate applied.\n";
            return 2;
        }
    }
    for (auto const &row : session.rows()) {
        if (row.current == kcfg::Setting::no and (row.evidence.hits.boot or row.evidence.hits.workload) and
            (row.locked or row.authority == kcfg::Authority::manual))
            std::cerr << row.symbol << ": " << row.reason << '\n';
    }
    std::cout << "Applied configuration to " << args.output.string() << '\n';
    return 0;
}

kcfg::Result<int> dispatch(std::span<char const *const> args) {
    if (args.size() > 1 and std::string_view{args[1]} == "--review") {
        if (args.size() != 8 or std::string_view{args[6]} != "--graph") return std::unexpected{std::string{kUsage}};
        if (not ::isatty(STDIN_FILENO) or not ::isatty(STDOUT_FILENO))
            return std::unexpected{"native review requires an interactive terminal; use ./kcfg --build-kernel candidate to build directly"};
        kcfg::ReviewFiles files{.plan = args[2], .submitted = args[3], .effective = args[4], .next = args[5], .graph = args[7]};
        auto review = kcfg::readNativeReview(files);
        if (not review) return std::unexpected{review.error()};
        auto const action = kcfg::showNativeReview(**review);
        if (action == kcfg::ReviewAction::close) return 2;
        if (auto ok = kcfg::writeReviewRequest(files.next, **review); not ok) return std::unexpected{ok.error()};
        return action == kcfg::ReviewAction::build ? 0 : 3;
    }
    auto const parsed = arguments(args);
    if (not parsed) return std::unexpected{parsed.error()};
    return run(*parsed);
}

} // namespace

int main(int const argc, char **const argv) {
    try {
        if (argc == 2 and std::string_view{argv[1]} == "--help") { std::cout << kUsage << '\n'; return 0; }
        auto const result = dispatch({argv, static_cast<std::size_t>(argc)});
        if (not result) { std::cerr << "kcfg-plan: " << result.error() << '\n'; return 1; }
        return *result;
    } catch (std::exception const &e) {
        std::cerr << "kcfg-plan: " << e.what() << '\n';
        return 1;
    }
}
