#include "ReviewView.h"

namespace kcfg::review {

ftxui::Decorator HitMap::bind(Action action, std::size_t row) {
    auto &region = regions.emplace_back(Region{{action, row}, {0, -1, 0, -1}});
    return ftxui::reflect(region.box);
}

std::optional<Target> HitMap::at(int x, int y) const {
    std::optional<Target> match;
    for (auto const &region : regions) {
        if (not region.box.Contain(x, y)) continue;
        if (region.target.action == Action::list and match) continue;
        if (region.target.action == Action::row and match and match->action != Action::list) continue;
        match = region.target;
    }
    return match;
}

void HitMap::clear() { regions.clear(); }

} // namespace kcfg::review
