#pragma once

#include "Boundary.h"

#include <ftxui/dom/elements.hpp>
#include <ftxui/screen/box.hpp>

#include <array>
#include <deque>
#include <optional>
#include <string_view>

namespace kcfg::review {

enum class Mode { normal, search, command, edit, help, settings, discard, actions };
enum class Action { list, row, editRow, actions, search, changes, edit, reset, conflict, analyze, undo, save, apply,
                    settings, help, quit, command, back, accept, yes, module, no, normalization, animations,
                    discard, helpUp, helpDown };

struct Command {
    Action action;
    std::string_view key;
    std::string_view label;
};

inline constexpr std::array commands{
    Command{Action::search, "/", "Find"}, Command{Action::changes, "d", "Changes"}, Command{Action::edit, "i", "Edit"},
    Command{Action::reset, "r", "Release"}, Command{Action::conflict, "c", "Conflict"}, Command{Action::analyze, "a", "Analyze"},
    Command{Action::undo, "u", "Undo"}, Command{Action::save, "s", "Save"}, Command{Action::apply, "A", "Apply"},
    Command{Action::settings, "S", "Settings"}, Command{Action::help, "?", "Help"}, Command{Action::command, ":", "Command"},
    Command{Action::quit, "q", "Quit"},
};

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
std::size_t helpLineCount();
ftxui::Element drawEditor(View const &view, Dimensions size, HitMap &hits);

} // namespace kcfg::review
