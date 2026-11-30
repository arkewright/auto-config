#pragma once

#include <algorithm>
#include <array>
#include <span>
#include <string_view>

namespace kcfg::review {

enum class Mode { normal, search, command, edit, help, settings, discard, actions };
enum class Action { list, row, editRow, actions, search, changes, edit, reset, conflict, analyze, undo, save, apply,
                    settings, help, quit, command, back, accept, yes, module, no, normalization, animations,
                    discard, helpUp, helpDown, down, up, halfDown, halfUp, pageDown, pageUp, first, last,
                    nextMatch, previousMatch, clearFilter, erase, clearInput, menuDown, menuUp };

struct Shortcut {
    Action action;
    std::string_view label;
    std::array<std::string_view, 3> keys;
    std::string_view detail{};
};

// The first key is the workspace mnemonic printed on toolbar and palette entries.
inline constexpr auto commands = std::to_array<Shortcut>({
    {Action::search, "Find", {"/"}, "Filter options by name"},
    {Action::changes, "Changes", {"d"}, "Toggle changed options only"},
    {Action::edit, "Edit", {"i", "Enter"}, "Edit current value"},
    {Action::reset, "Release", {"r"}, "Release manual choice"},
    {Action::conflict, "Conflict", {"c"}, "Next dependency conflict"},
    {Action::analyze, "Analyze", {"a"}, "Analyze runtime evidence"},
    {Action::undo, "Undo", {"u"}, "Undo last change"},
    {Action::save, "Save", {"s"}, "Save draft and stay"},
    {Action::apply, "Apply", {"A"}, "Apply and exit on success"},
    {Action::settings, "Settings", {"S"}}, {Action::help, "Help", {"?"}},
    {Action::command, "Command", {":"}, "Enter a command"}, {Action::quit, "Quit", {"q"}, "Quit; confirm unsaved edits"},
});
inline constexpr auto browseKeys = std::to_array<Shortcut>({
    {Action::actions, "Actions", {"Space"}, "Open action menu"},
    {Action::down, "Next option", {"j", "Down"}}, {Action::up, "Previous option", {"k", "Up"}},
    {Action::first, "First option", {"gg", "Home"}}, {Action::last, "Last option", {"G", "End"}},
    {Action::halfDown, "Half page down", {"Ctrl-d"}}, {Action::halfUp, "Half page up", {"Ctrl-u"}},
    {Action::pageDown, "Page down", {"PgDn", "Ctrl-f"}}, {Action::pageUp, "Page up", {"PgUp", "Ctrl-b"}},
    {Action::nextMatch, "Next match", {"n"}}, {Action::previousMatch, "Previous match", {"N"}},
    {Action::clearFilter, "Clear search filter", {"Esc"}},
});
inline constexpr auto inputKeys = std::to_array<Shortcut>({
    {Action::erase, "Delete last character", {"Backspace"}}, {Action::clearInput, "Clear input", {"Ctrl-u"}},
    {Action::accept, "Confirm search or run command", {"Enter"}}, {Action::back, "Cancel input", {"Esc"}},
});
inline constexpr auto menuKeys = std::to_array<Shortcut>({
    {Action::menuDown, "Next item", {"j", "Down"}}, {Action::menuUp, "Previous item", {"k", "Up"}},
    {Action::accept, "Run action or toggle setting", {"Enter", "Space"}}, {Action::back, "Back", {"Esc", "q"}},
});
inline constexpr auto editKeys = std::to_array<Shortcut>({
    {Action::yes, "Built-in", {"y"}}, {Action::module, "Module", {"m"}}, {Action::no, "Disabled", {"n"}},
    {Action::back, "Cancel edit", {"Esc"}},
});
inline constexpr auto discardKeys = std::to_array<Shortcut>({
    {Action::discard, "Discard edits and quit", {"y"}}, {Action::back, "Keep editing", {"n", "Esc"}},
});
inline constexpr auto helpKeys = std::to_array<Shortcut>({
    {Action::helpDown, "Scroll down", {"j", "Down"}}, {Action::helpUp, "Scroll up", {"k", "Up"}},
    {Action::back, "Close help", {"Esc", "q", "?"}},
});
inline constexpr auto globalKeys = std::to_array<Shortcut>({
    {Action::quit, "Quit; confirm unsaved edits", {"Ctrl-c"}},
});

struct KeyGroup { std::string_view title; unsigned modes; std::span<Shortcut const> items; };
constexpr unsigned modeBit(Mode mode) { return 1U << static_cast<unsigned>(mode); }
inline constexpr std::array keyGroups{
    KeyGroup{"Workspace actions", modeBit(Mode::normal), commands},
    KeyGroup{"Browse and search", modeBit(Mode::normal), browseKeys},
    KeyGroup{"Every screen", ~0U, globalKeys},
    KeyGroup{"Find and command input", modeBit(Mode::search) | modeBit(Mode::command), inputKeys},
    KeyGroup{"Actions and settings", modeBit(Mode::actions) | modeBit(Mode::settings), menuKeys},
    KeyGroup{"Edit value", modeBit(Mode::edit), editKeys},
    KeyGroup{"Discard confirmation", modeBit(Mode::discard), discardKeys},
    KeyGroup{"Help panel", modeBit(Mode::help), helpKeys},
};

struct ColonCommand { std::string_view name; Action action; std::string_view label{}; };
inline constexpr std::array colonCommands{
    ColonCommand{"w", Action::save}, ColonCommand{"wq", Action::apply}, ColonCommand{"apply", Action::apply},
    ColonCommand{"q", Action::quit}, ColonCommand{"q!", Action::discard, "Discard unsaved edits and quit"}, ColonCommand{"analyze", Action::analyze},
    ColonCommand{"undo", Action::undo}, ColonCommand{"help", Action::help}, ColonCommand{"settings", Action::settings},
};

inline Shortcut const *shortcut(Mode mode, std::string_view key) {
    if (not key.empty()) for (auto const &group : keyGroups) {
        if (not (group.modes & modeBit(mode))) continue;
        for (auto const &item : group.items) if (std::ranges::contains(item.keys, key)) return &item;
    }
    return nullptr;
}

} // namespace kcfg::review
