#pragma once

#include "Boundary.h"
#include "ReviewKeys.h"

#include <ftxui/dom/elements.hpp>
#include <ftxui/screen/box.hpp>

#include <deque>
#include <optional>
#include <string_view>

namespace kcfg::review {

struct Target {
    Action action;
    std::size_t row{}; // Index in Session::rows() for row and editRow.
    bool operator==(Target const &) const = default;
};

class HitMap {
public:
    ftxui::Decorator bind(Action action, std::size_t row = 0);
    std::optional<Target> at(int x, int y) const;
    void clear();
private:
    struct Region { Target target; ftxui::Box box; };
    std::deque<Region> regions; // reflect() borrows the box until the frame is drawn.
};

struct Dimensions { int width, height; };

struct View {
    Mode mode;
    std::span<Row const> rows;
    std::span<std::size_t const> visible;
    std::span<Conflict const> conflicts;
    std::size_t cursor, first, changedCount, menuCursor, helpOffset;
    bool dirty, changesOnly, error, awaitingG;
    EditorSettings settings;
    std::string_view filter, command, message;
    std::optional<Target> hover;
    float phase; // 0 at the start of a transition, 1 when settled.
};

std::size_t pageSize(Dimensions size);
std::size_t helpPageSize(Dimensions size);
std::size_t helpLineCount(Dimensions size);
ftxui::Element drawEditor(View const &view, Dimensions size, HitMap &hits);

} // namespace kcfg::review
