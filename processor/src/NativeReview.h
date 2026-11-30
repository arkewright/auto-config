#pragma once

#include <kcfg/Graph.h>

#include <span>

namespace kcfg {

struct NativeRow {
    std::string symbol, analysis, submitted, effective;
    std::string reason, authority;
    Evidence evidence;
    bool reported{}, different{}, editable{}, tristate{};
    std::optional<Setting> pending;
};

struct NativeReviewInputs {
    std::string_view analysis, submitted, effective, report, overrides;
};

struct NativeReview {
    virtual ~NativeReview() = default;
    virtual std::span<NativeRow const> rows() const = 0;
    virtual std::size_t differenceCount() const = 0;
    virtual std::size_t pendingCount() const = 0;
    virtual Result<void> set(std::string const &symbol, std::optional<Setting> value) = 0;
    virtual std::string nextRequest() const = 0;
};

Result<std::unique_ptr<NativeReview>> openNativeReview(NativeReviewInputs const &inputs, DependencyGraph const &graph);

enum class ReviewAction { close, repeat, build };
ReviewAction showNativeReview(NativeReview &review);

} // namespace kcfg
