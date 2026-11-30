#include "Boundary.h"
#include "NativeReview.h"

#include <fcntl.h>
#include <linux/fs.h>
#include <spawn.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <system_error>
#include <utility>

namespace kcfg {
namespace fs = std::filesystem;
namespace {

constexpr std::size_t kMiB = 1024 * 1024;

std::string failure(fs::path const &path, int const code) {
    return path.string() + ": " + std::error_code{code, std::generic_category()}.message();
}

struct Descriptor {
    explicit Descriptor(int const fd_) : fd{fd_} {}
    ~Descriptor() { ::close(fd); }
    Descriptor(Descriptor const &) = delete;
    Descriptor &operator=(Descriptor const &) = delete;
    int get() const { return fd; }
private:
    int fd;
};

Result<std::string> readFile(fs::path const &path, std::size_t const limit) {
    auto const fd = ::open(path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return std::unexpected{failure(path, errno)};
    auto const file = Descriptor{fd};
    struct stat info{};
    if (::fstat(file.get(), &info) < 0) return std::unexpected{failure(path, errno)};
    if (not S_ISREG(info.st_mode) or not std::in_range<std::size_t>(info.st_size) or
        static_cast<std::size_t>(info.st_size) > limit)
        return std::unexpected{path.string() + ": expected a size-limited regular file"};
    auto bytes = std::string(static_cast<std::size_t>(info.st_size), '\0');
    std::size_t used{};
    char extra{};
    while (true) {
        auto const full = used == bytes.size();
        auto const count = ::read(file.get(), full ? &extra : bytes.data() + used, full ? 1 : bytes.size() - used);
        if (count < 0 and errno == EINTR) continue;
        if (count < 0) return std::unexpected{failure(path, errno)};
        if (count == 0 and full) return bytes;
        if (count == 0 or full) return std::unexpected{path.string() + ": file changed during read"};
        used += static_cast<std::size_t>(count);
    }
}

struct StagingDirectory {
    explicit StagingDirectory(fs::path path_) : path{std::move(path_)} {}
    StagingDirectory(StagingDirectory const &) = delete;
    StagingDirectory &operator=(StagingDirectory const &) = delete;
    ~StagingDirectory() {
        if (not path.empty()) {
            std::error_code ignored;
            fs::remove_all(path, ignored);
        }
    }

    Result<void> write(std::string_view const name, std::string const &data) const {
        auto const file = path / name;
        auto output = std::ofstream{file, std::ios::binary};
        output << data;
        output.close();
        if (not output) return std::unexpected{file.string() + ": could not write"};
        return {};
    }

    Result<void> publishFile(fs::path const &file, fs::path const &destination) const {
        if (::rename((path / file).c_str(), destination.c_str()) != 0)
            return std::unexpected{failure(destination, errno)};
        return {};
    }

    Result<void> publish(fs::path const &destination) {
        if (::renameat2(AT_FDCWD, path.c_str(), AT_FDCWD, destination.c_str(), RENAME_NOREPLACE) != 0)
            return std::unexpected{failure(destination, errno)};
        path.clear();
        return {};
    }

private:
    fs::path path;
};

Result<void> runOlddefconfig(fs::path const &objectDir, std::span<std::string const> kbuild) {
    std::vector<std::string> args{"make"};
    args.insert(args.end(), kbuild.begin(), kbuild.end());
    args.insert(args.end(), {"O=" + objectDir.string(), "KCONFIG_CONFIG=.config", "olddefconfig"});
    std::vector<char *> argv;
    for (auto &arg : args) argv.push_back(arg.data());
    argv.push_back(nullptr);

    // Keep Kbuild output out of the editor terminal; surface its diagnostic on failure.
    auto const log = objectDir / "olddefconfig.log";
    posix_spawn_file_actions_t io;
    int rc = ::posix_spawn_file_actions_init(&io);
    if (rc) return std::unexpected{failure("make", rc)};
    rc = ::posix_spawn_file_actions_addopen(&io, STDIN_FILENO, "/dev/null", O_RDONLY, 0);
    if (not rc) rc = ::posix_spawn_file_actions_addopen(&io, STDOUT_FILENO, "/dev/null", O_WRONLY, 0);
    if (not rc) rc = ::posix_spawn_file_actions_addopen(&io, STDERR_FILENO, log.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600);
    pid_t pid{};
    if (not rc) rc = ::posix_spawnp(&pid, argv.front(), &io, nullptr, argv.data(), environ);
    ::posix_spawn_file_actions_destroy(&io);
    if (rc) return std::unexpected{failure("make", rc)};

    int status{};
    while (::waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return std::unexpected{failure("make", errno)};
    }
    if (WIFEXITED(status) and WEXITSTATUS(status) == 0) return {};
    auto message = WIFEXITED(status) ? "make exited with " + std::to_string(WEXITSTATUS(status)) :
                                      "make terminated by signal " + std::to_string(WTERMSIG(status));
    std::ifstream output{log};
    for (std::string line; std::getline(output, line);) {
        if (not line.empty()) { message += ": " + line; break; }
    }
    return std::unexpected{std::move(message)};
}

Result<void> replaceEditorFile(fs::path const &path, std::string const &data) {
    auto pattern = (path.parent_path() / ".kcfg-editor-XXXXXX").string();
    if (not ::mkdtemp(pattern.data())) return std::unexpected{failure(path.parent_path(), errno)};
    auto stage = StagingDirectory{pattern};
    if (auto ok = stage.write("new", data); not ok) return ok;
    return stage.publishFile("new", path);
}

} // namespace

Result<Campaign> readCampaign(fs::path const &directory) {
    auto const id = readFile(directory / "campaign.id", 65);
    if (not id) return std::unexpected{id.error()};
    auto const baseline = readFile(directory / "baseline.config", 32 * kMiB);
    if (not baseline) return std::unexpected{baseline.error()};
    auto const scope = readFile(directory / "scope.tsv", 64 * kMiB);
    if (not scope) return std::unexpected{scope.error()};
    auto const coverage = readFile(directory / "coverage.tsv", 4 * kMiB);
    if (not coverage) return std::unexpected{coverage.error()};
    return parseCampaign({.id = *id, .baseline = *baseline, .scope = *scope, .coverage = *coverage});
}

Result<std::vector<Hits>> readRuns(Campaign const &campaign, std::span<fs::path const> const traces) {
    if (traces.empty()) return std::unexpected{"at least one completed trace is required"};
    auto combined = std::vector<Hits>(campaign.units.size());
    for (auto const &path : traces) {
        auto const bytes = readFile(path, 4 * kMiB);
        if (not bytes) return std::unexpected{bytes.error()};
        auto const run = parseTrace(*bytes, campaign);
        if (not run) return std::unexpected{path.string() + ": " + run.error()};
        for (std::size_t i{}; i < combined.size(); ++i) includeHits(combined[i], (*run)[i]);
    }
    return combined;
}

Result<std::unique_ptr<DependencyGraph>> readGraph(fs::path const &path) {
    auto bytes = readFile(path, 128 * kMiB);
    if (not bytes) return std::unexpected{bytes.error()};
    auto graph = parseGraph(*bytes);
    if (not graph) return std::unexpected{path.string() + ": " + graph.error()};
    return graph;
}

Result<std::unique_ptr<NativeReview>> readNativeReview(ReviewFiles const &files) {
    auto const analysis = readFile(files.plan / "requested.config", 32 * kMiB);
    if (not analysis) return std::unexpected{analysis.error()};
    auto const submitted = readFile(files.submitted, 32 * kMiB);
    if (not submitted) return std::unexpected{submitted.error()};
    auto const effective = readFile(files.effective, 32 * kMiB);
    if (not effective) return std::unexpected{effective.error()};
    auto const report = readFile(files.plan / "report.tsv", 64 * kMiB);
    if (not report) return std::unexpected{report.error()};
    auto const overrides = readFile(files.plan / "overrides.tsv", 4 * kMiB);
    if (not overrides) return std::unexpected{overrides.error()};
    auto const graph = readGraph(files.graph);
    if (not graph) return std::unexpected{graph.error()};
    return openNativeReview({.analysis = *analysis, .submitted = *submitted, .effective = *effective,
                             .report = *report, .overrides = *overrides}, **graph);
}

Result<void> writeReviewRequest(fs::path const &next, NativeReview const &review) {
    if (not review.pendingCount()) return {};
    std::ofstream output{next, std::ios::binary | std::ios::noreplace};
    output << review.nextRequest();
    output.close();
    if (not output) return std::unexpected{next.string() + ": could not write new review request"};
    return {};
}

Result<Opinions> readOpinions(fs::path const &path) {
    auto bytes = readFile(path, 4 * kMiB);
    if (not bytes) return std::unexpected{bytes.error()};
    auto opinions = parseOpinions(*bytes);
    if (not opinions) return std::unexpected{path.string() + ": " + opinions.error()};
    return opinions;
}

Result<void> loadDraft(fs::path const &path, Session &session) {
    std::error_code ec;
    if (not fs::exists(path, ec) and not ec) return {};
    auto bytes = readFile(path, 4 * kMiB);
    if (not bytes) return std::unexpected{bytes.error()};
    if (auto ok = session.restoreDraft(*bytes); not ok) return std::unexpected{path.string() + ": " + ok.error()};
    return {};
}

Result<void> saveDraft(fs::path const &path, Session &session) {
    if (auto ok = replaceEditorFile(path, session.draftText()); not ok) return ok;
    session.markSaved();
    return {};
}

Result<EditorSettings> readSettings(fs::path const &path) {
    std::error_code ec;
    if (not fs::exists(path, ec) and not ec) return EditorSettings{};
    auto text = readFile(path, 4096);
    if (not text) return std::unexpected{text.error()};
    std::optional<bool> normalization, animations;
    auto remaining = std::string_view{*text};
    while (not remaining.empty()) {
        auto const end = remaining.find('\n');
        auto const row = remaining.substr(0, end);
        auto const eq = row.find('=');
        auto const name = row.substr(0, eq);
        auto *field = name == "check_normalization" ? &normalization : name == "animations" ? &animations : nullptr;
        if (not field or field->has_value() or eq == row.npos or end == remaining.npos)
            return std::unexpected{path.string() + ": invalid or duplicate setting: " + std::string{name}};
        auto const value = row.substr(eq + 1);
        if (value != "on" and value != "off") return std::unexpected{path.string() + ": expected on or off for " + std::string{name}};
        *field = value == "on";
        remaining.remove_prefix(end + 1);
    }
    if (not normalization and not animations) return std::unexpected{path.string() + ": empty settings file"};
    EditorSettings result;
    result.checkNormalization = normalization.value_or(result.checkNormalization);
    result.animations = animations.value_or(result.animations);
    return result;
}

Result<void> saveSettings(fs::path const &path, EditorSettings const settings) {
    auto flag = [](bool value) { return value ? "on\n" : "off\n"; };
    return replaceEditorFile(path, std::string{"check_normalization="} + flag(settings.checkNormalization) +
                                   "animations=" + flag(settings.animations));
}

Result<void> checkNormalization(std::string const &request, std::span<std::string const> kbuild) {
    auto error = [](std::string const &why) { return std::unexpected{"olddefconfig: " + why}; };
    if (kbuild.empty()) return error("no Kbuild context; use ./kcfg --plan or supply --kbuild -C /path/to/linux");
    std::error_code ec;
    auto temp = fs::temp_directory_path(ec);
    if (ec) return error(ec.message());
    temp = fs::absolute(temp, ec);
    if (ec) return error(ec.message());
    auto pattern = (temp / "kcfg-olddefconfig-XXXXXX").string();
    if (not ::mkdtemp(pattern.data())) return error(failure(temp, errno));
    auto const objectDir = fs::path{pattern};
    auto workspace = StagingDirectory{objectDir};
    if (auto ok = workspace.write(".config", request); not ok) return error(ok.error());
    if (auto ok = runOlddefconfig(objectDir, kbuild); not ok) return error(ok.error());
    auto const effective = readFile(objectDir / ".config", 32 * kMiB);
    if (not effective) return error(effective.error());
    if (auto ok = compareConfigValues(request, *effective); not ok) return error(ok.error());
    return {};
}

Result<void> publishNew(fs::path const &destination, Bundle const &bundle) {
    auto target = destination;
    while (target.has_relative_path() and target.filename().empty()) target = target.parent_path();
    auto const leaf = target.filename();
    if (leaf.empty() or leaf == "." or leaf == "..") return std::unexpected{"expected a new output directory name"};
    auto pattern = (target.parent_path() / ".kcfg-plan-XXXXXX").string();
    if (not ::mkdtemp(pattern.data())) return std::unexpected{failure(target.parent_path(), errno)};
    auto stage = StagingDirectory{pattern};
    using File = std::pair<std::string_view, std::string const *>;
    for (auto const &[name, data] : std::array<File, 6>{{{"campaign.id", &bundle.identity}, {"requested.config", &bundle.config},
            {"changes.tsv", &bundle.changes}, {"modules-load.late", &bundle.lateModules}, {"report.tsv", &bundle.report},
            {"overrides.tsv", &bundle.overrides}}}) {
        auto const written = stage.write(name, *data);
        if (not written) return written;
    }
    return stage.publish(target);
}

} // namespace kcfg
