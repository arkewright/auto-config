#pragma once

#include <kcfg/Session.h>

#include <filesystem>
#include <functional>
#include <span>

namespace kcfg {

Result<Campaign> readCampaign(std::filesystem::path const &directory);
Result<std::vector<Hits>> readRuns(Campaign const &campaign,
                                   std::span<std::filesystem::path const> traces);
Result<std::unique_ptr<DependencyGraph>> readGraph(std::filesystem::path const &path);
Result<Opinions> readOpinions(std::filesystem::path const &path);
Result<void> loadDraft(std::filesystem::path const &path, Session &session);
Result<void> saveDraft(std::filesystem::path const &path, Session &session);
Result<void> publishNew(std::filesystem::path const &destination, Bundle const &bundle);

struct NativeReview;
struct ReviewFiles {
    std::filesystem::path plan, submitted, effective, next, graph;
};
Result<std::unique_ptr<NativeReview>> readNativeReview(ReviewFiles const &files);
Result<void> writeReviewRequest(std::filesystem::path const &next, NativeReview const &review);

struct EditorSettings {
    bool checkNormalization{};
    bool animations{true};
};

Result<EditorSettings> readSettings(std::filesystem::path const &path);
Result<void> saveSettings(std::filesystem::path const &path, EditorSettings settings);
Result<void> checkNormalization(std::string const &request, std::span<std::string const> kbuild);

struct EditorFiles {
    std::function<Result<void>()> save;
    std::function<Result<void>()> apply;
    std::function<Result<void>(EditorSettings)> saveSettings;
};

bool editConfiguration(Session &session, EditorSettings &settings, EditorFiles const &files);

} // namespace kcfg
