#pragma once

#include <ftxui/component/animation.hpp>

#include <chrono>
#include <optional>

namespace kcfg::review {

class Highlight {
public:
    Highlight() = default;
    Highlight(Highlight const &) = delete;
    Highlight &operator=(Highlight const &) = delete;

    void restart(bool enabled) {
        animator.reset();
        value = enabled ? 0.F : 1.F;
        if (enabled) animator.emplace(&value, 1.F, std::chrono::milliseconds{180}, ftxui::animation::easing::CubicOut);
    }

    void tick(ftxui::animation::Params &params) {
        if (not animator) return;
        animator->OnAnimation(params);
        if (value >= 1.F) animator.reset();
    }

    float phase() const { return value; }

private:
    float value{1.F};
    std::optional<ftxui::animation::Animator> animator;
};

} // namespace kcfg::review
