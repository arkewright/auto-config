#pragma once

#include <cstddef>
#include <expected>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace kcfg {

template<typename T>
using Result = std::expected<T, std::string>;

enum struct Setting { absent, no, module, yes, other };
enum struct Policy { keep, drop, defer, automatic };

struct Baseline {
    std::vector<std::string> lines;
    struct Entry {
        std::size_t line;
        Setting value;
    };
    std::map<std::string, Entry> entries;
    bool trailingNewline{};
};

struct ScopeOwner {
    std::string module;
    std::optional<Policy> policy;
    bool incomplete{};
};

struct Unit {
    std::vector<std::string> owners;
    bool observable{true};
    bool covered{};
};

struct Hits {
    bool boot{};
    bool workload{};
    bool init{};
};

struct Campaign {
    std::string id;
    Baseline baseline;
    std::vector<Unit> units; // Indexed by wire ID minus one.
    std::map<std::string, ScopeOwner> owners;
};

struct CampaignText {
    std::string_view id;
    std::string_view baseline;
    std::string_view scope;
    std::string_view coverage;
};

struct Evidence {
    Hits hits;
    std::size_t covered{};
    std::size_t total{};
    bool incomplete{};
};

using Opinions = std::map<std::string, Setting>;

inline constexpr std::string_view kReportHeader{"symbol\tbefore\trequested\tboot\tworkload\tinit\tcovered_units\ttotal_units\treason"};

struct Bundle {
    std::string identity;
    std::string config;
    std::string changes;
    std::string lateModules;
    std::string report;
    std::string overrides;
};

Result<void> compareConfigValues(std::string_view requested, std::string_view effective);
Result<Opinions> parseOpinions(std::string_view text);
Result<Campaign> parseCampaign(CampaignText const &inputs);
Result<std::vector<Hits>> parseTrace(std::string_view trace, Campaign const &campaign);
void includeHits(Hits &all, Hits next);
std::string_view settingText(Setting value);

} // namespace kcfg
