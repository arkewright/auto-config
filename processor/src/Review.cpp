#include "ReviewMotion.h"
#include "ReviewView.h"

#include <ftxui/component/component_base.hpp>
#include <ftxui/component/event.hpp>
#include <ftxui/component/screen_interactive.hpp>

#include <algorithm>
#include <utility>

namespace kcfg::review {
namespace {
using namespace ftxui;

Dimensions terminalSize() {
    auto const size = Terminal::Size();
    return {size.dimx, size.dimy};
}

std::size_t advance(std::size_t pos, std::size_t last, std::size_t step, bool down) {
    pos = std::min(pos, last);
    return down ? pos + std::min(step, last - pos) : pos - std::min(step, pos);
}

std::string_view keyName(Event const &event) {
    static const std::pair<Event const *, std::string_view> named[]{
        {&Event::ArrowUp, "Up"}, {&Event::ArrowDown, "Down"}, {&Event::Home, "Home"}, {&Event::End, "End"},
        {&Event::PageDown, "PgDn"}, {&Event::PageUp, "PgUp"}, {&Event::Return, "Enter"},
        {&Event::Escape, "Esc"}, {&Event::Backspace, "Backspace"}, {&Event::CtrlC, "Ctrl-c"},
        {&Event::CtrlD, "Ctrl-d"}, {&Event::CtrlU, "Ctrl-u"}, {&Event::CtrlF, "Ctrl-f"}, {&Event::CtrlB, "Ctrl-b"},
    };
    for (auto const &[key, name] : named) if (event == *key) return name;
    if (event.input() == " ") return "Space";
    if (event.input() == "\x1b[1~") return "Home";
    if (event.input() == "\x1b[4~") return "End";
    return event.input().size() == 1 ? std::string_view{event.input()} : std::string_view{};
}

bool matches(std::string const &name, std::string const &query) {
    auto const fold = [](char c) { return c >= 'a' and c <= 'z' ? c - ('a' - 'A') : c; };
    return query.empty() or std::search(name.begin(), name.end(), query.begin(), query.end(),
        [&](char a, char b) { return fold(a) == fold(b); }) != name.end();
}

class Editor final : public ComponentBase {
public:
    Editor(Session &session_, EditorSettings &settings_, EditorFiles const &files_, ScreenInteractive &screen_)
        : session{session_}, settings{settings_}, files{files_}, screen{screen_} { refresh(); }

    bool applied() const { return published; }

private:
    Session &session;
    EditorSettings &settings;
    EditorFiles const &files;
    ScreenInteractive &screen;
    Mode mode{Mode::normal};
    std::vector<std::size_t> visible;
    std::vector<Conflict> conflicts;
    std::size_t cursor{}, first{}, changedCount{}, conflictIndex{}, menuCursor{}, helpOffset{};
    std::string filter, previousFilter, command, message;
    std::size_t previousRow{};
    bool changesOnly{}, error{}, awaitingG{}, published{};

    HitMap hits;
    Dimensions frameSize{};
    Mode frameMode{Mode::normal};
    bool freshFrame{};
    std::optional<Target> hover, pressed;
    Highlight highlight;

    void pulse() { highlight.restart(settings.animations); }
    void OnAnimation(animation::Params &params) override { highlight.tick(params); }

    void invalidatePointer() {
        freshFrame = false;
        pressed.reset();
        hover.reset();
    }

    std::size_t rowIndex() const { return visible.empty() ? 0 : visible[cursor]; }

    void fitViewport(std::size_t page) {
        if (cursor < first) first = cursor;
        if (cursor - first >= page) first = cursor + 1 - page;
        first = std::min(first, visible.size() - std::min(page, visible.size()));
    }

    void filterRows(std::size_t anchor) {
        visible.clear();
        auto const &rows = session.rows();
        for (std::size_t i = 0; i < rows.size(); ++i) {
            auto const &row = rows[i];
            if ((not changesOnly or row.before != row.current) and matches(row.symbol, filter)) visible.push_back(i);
        }
        auto const found = std::ranges::lower_bound(visible, anchor);
        cursor = visible.empty() ? 0 : std::min(visible.size() - 1, static_cast<std::size_t>(found - visible.begin()));
        fitViewport(pageSize(terminalSize()));
    }

    void refresh() {
        conflicts = session.conflicts();
        conflictIndex = 0;
        changedCount = static_cast<std::size_t>(std::ranges::count_if(session.rows(),
            [](Row const &row) { return row.before != row.current; }));
        filterRows(rowIndex());
    }

    void tell(std::string text, bool failed = false) { message = std::move(text); error = failed; }

    bool outcome(Result<void> result, std::string success) {
        if (not result) { tell(std::move(result).error(), true); return false; }
        tell(std::move(success));
        return true;
    }

    void quit() {
        if (session.dirty()) mode = Mode::discard;
        else screen.Exit();
    }

    void changePreference(bool motion) {
        menuCursor = motion ? 1 : 0;
        auto next = settings;
        auto &value = motion ? next.animations : next.checkNormalization;
        value = not value;
        if (outcome(files.saveSettings(next), "Workspace settings saved")) settings = next;
    }

    void jumpConflict() {
        if (conflicts.empty()) { tell("No dependency conflicts"); return; }
        auto const &issue = conflicts[conflictIndex];
        conflictIndex = (conflictIndex + 1) % conflicts.size();
        auto const &rows = session.rows();
        for (auto const &symbol : issue.symbols) {
            auto const it = std::ranges::lower_bound(rows, symbol, {}, &Row::symbol);
            if (it == rows.end() or it->symbol != symbol) continue;
            filter.clear(); changesOnly = false;
            filterRows(static_cast<std::size_t>(it - rows.begin()));
            break;
        }
        tell(issue.message, true);
    }

    void moveHelp(bool down, std::size_t step) {
        auto const size = terminalSize();
        auto const count = helpLineCount(size);
        helpOffset = advance(helpOffset, count - std::min(count, helpPageSize(size)), step, down);
    }

    void enterCommand() {
        mode = Mode::normal;
        for (auto const &entry : colonCommands) if (command == entry.name) return perform({entry.action});
        tell("Unknown command: " + command, true);
    }

    void perform(Target target) {
        awaitingG = false;
        if (mode == Mode::actions and std::ranges::contains(commands, target.action, &Shortcut::action)) mode = Mode::normal;
        switch (target.action) {
        case Action::list: break;
        case Action::row: case Action::editRow: {
            auto const found = std::ranges::lower_bound(visible, target.row);
            if (found == visible.end() or *found != target.row) break;
            cursor = static_cast<std::size_t>(found - visible.begin());
            if (target.action == Action::editRow) mode = Mode::edit;
            break;
        }
        case Action::actions: mode = Mode::actions; menuCursor = 0; break;
        case Action::search:
            mode = Mode::search; previousFilter = filter; previousRow = rowIndex(); filter.clear(); filterRows(previousRow); tell("");
            break;
        case Action::command: mode = Mode::command; command.clear(); break;
        case Action::changes: changesOnly = not changesOnly; filterRows(rowIndex()); break;
        case Action::conflict: jumpConflict(); break;
        case Action::edit: if (not visible.empty()) mode = Mode::edit; break;
        case Action::yes: case Action::module: case Action::no: {
            mode = Mode::normal;
            if (visible.empty()) break;
            auto const symbol = session.rows()[rowIndex()].symbol;
            auto const value = target.action == Action::yes ? Setting::yes : target.action == Action::module ? Setting::module : Setting::no;
            if (outcome(session.edit(symbol, value), symbol + " = " + std::string{settingText(value)})) refresh();
            break;
        }
        case Action::reset:
            if (not visible.empty() and outcome(session.reset(session.rows()[rowIndex()].symbol), "Manual choice released")) refresh();
            break;
        case Action::analyze: if (outcome(session.analyze(), "Analysis complete")) refresh(); break;
        case Action::undo: if (outcome(session.undo(), "Undone")) refresh(); break;
        case Action::save: outcome(files.save(), "Draft saved"); break;
        case Action::apply: if (outcome(files.apply(), "Applied")) { published = true; screen.Exit(); } break;
        case Action::settings: mode = Mode::settings; menuCursor = 0; tell(""); break;
        case Action::normalization: changePreference(false); break;
        case Action::animations: changePreference(true); break;
        case Action::help: mode = Mode::help; helpOffset = 0; break;
        case Action::helpUp: moveHelp(false, 1); break;
        case Action::helpDown: moveHelp(true, 1); break;
        case Action::quit: quit(); break;
        case Action::discard: screen.Exit(); break;
        case Action::back:
            if (mode == Mode::search) { filter = previousFilter; filterRows(previousRow); }
            mode = Mode::normal;
            break;
        case Action::accept:
            if (mode == Mode::command) enterCommand();
            else if (mode == Mode::actions) perform({commands[menuCursor].action});
            else if (mode == Mode::settings) perform({menuCursor == 0 ? Action::normalization : Action::animations});
            else mode = Mode::normal;
            break;
        case Action::menuUp: case Action::menuDown:
            menuCursor = advance(menuCursor, mode == Mode::settings ? 1 : commands.size() - 1, 1, target.action == Action::menuDown);
            break;
        case Action::clearFilter: { auto anchor = rowIndex(); filter.clear(); filterRows(anchor); tell(""); break; }
        case Action::erase: case Action::clearInput: {
            auto &buffer = mode == Mode::search ? filter : command;
            if (target.action == Action::clearInput) buffer.clear();
            else if (not buffer.empty()) buffer.pop_back();
            if (mode == Mode::search) filterRows(previousRow);
            break;
        }
        case Action::first: cursor = 0; break;
        case Action::last: if (not visible.empty()) cursor = visible.size() - 1; break;
        case Action::nextMatch: case Action::previousMatch:
            if (visible.empty()) break;
            if (filter.empty()) tell("Use / to search first");
            else cursor = (cursor + (target.action == Action::nextMatch ? 1 : visible.size() - 1)) % visible.size();
            break;
        case Action::down: case Action::up: case Action::halfDown: case Action::halfUp: case Action::pageDown: case Action::pageUp: {
            if (visible.empty()) break;
            auto const action = target.action;
            auto const page = pageSize(terminalSize());
            auto const step = action == Action::halfDown or action == Action::halfUp ? std::max<std::size_t>(1, page / 2) :
                action == Action::pageDown or action == Action::pageUp ? page : 1;
            cursor = advance(cursor, visible.size() - 1, step, action == Action::down or action == Action::halfDown or action == Action::pageDown);
            break;
        }
        }
    }

    Element OnRender() override {
        auto const size = terminalSize();
        if (size.width != frameSize.width or size.height != frameSize.height) {
            invalidatePointer();
            if (mode == Mode::help) moveHelp(false, 0);
        }
        fitViewport(pageSize(size));
        hits.clear();
        frameSize = size; frameMode = mode; freshFrame = true;
        return drawEditor({.mode = mode, .rows = session.rows(), .visible = visible, .conflicts = conflicts,
            .cursor = cursor, .first = first, .changedCount = changedCount, .menuCursor = menuCursor, .helpOffset = helpOffset,
            .dirty = session.dirty(), .changesOnly = changesOnly, .error = error, .awaitingG = awaitingG, .settings = settings,
            .filter = filter, .command = command, .message = message, .hover = hover, .phase = highlight.phase()}, size, hits);
    }

    bool pointer(Mouse const &mouse) {
        auto const size = terminalSize();
        if (frameMode != mode or size.width != frameSize.width or size.height != frameSize.height) {
            invalidatePointer(); return true;
        }
        auto const target = hits.at(mouse.x, mouse.y);
        bool const down = mouse.button == Mouse::WheelDown;
        if (down or mouse.button == Mouse::WheelUp) {
            if (mouse.motion != Mouse::Pressed) return true;
            pressed.reset();
            if (mode == Mode::help) moveHelp(down, 3);
            else if (mode == Mode::actions) menuCursor = advance(menuCursor, commands.size() - 1, 1, down);
            else if (mode == Mode::normal and not visible.empty() and target and (target->action == Action::list or
                     target->action == Action::row or target->action == Action::editRow)) {
                auto const page = std::min(visible.size(), pageSize(size));
                first = advance(first, visible.size() - page, 3, down);
                cursor = std::clamp(advance(cursor, visible.size() - 1, 3, down), first, first + page - 1);
            } else return true;
            invalidatePointer(); awaitingG = false; pulse();
            return true;
        }
        if (not freshFrame) return true;
        if (mouse.motion == Mouse::Moved) {
            hover = target;
            if (pressed != target) pressed.reset();
        } else if (mouse.button == Mouse::Left and mouse.motion == Mouse::Pressed) {
            pressed = hover = target;
        } else if (mouse.motion == Mouse::Released and (mouse.button == Mouse::Left or mouse.button == Mouse::None)) {
            auto const start = std::exchange(pressed, {});
            if (target and target->action != Action::list and start == target) {
                invalidatePointer(); perform(*target); pulse();
            }
        }
        return true;
    }

    bool key(Event const &event) {
        auto name = keyName(event);
        if (mode == Mode::normal and name == "g") {
            if (not awaitingG) { awaitingG = true; return true; }
            name = "gg";
        }
        awaitingG = false;
        if (auto const *item = shortcut(mode, name)) { perform({item->action}); return true; }
        if (mode != Mode::search and mode != Mode::command) return mode != Mode::normal;
        if (not event.is_character() or not std::ranges::all_of(event.input(), [](char c) { return c >= ' ' and c <= '~'; })) return false;
        (mode == Mode::search ? filter : command) += event.input();
        if (mode == Mode::search) filterRows(previousRow);
        return true;
    }

    bool OnEvent(Event event) override {
        if (event.is_mouse()) return pointer(event.mouse());
        invalidatePointer();
        if (not key(event)) return false;
        pulse();
        return true;
    }
};

} // namespace
} // namespace kcfg::review

namespace kcfg {

bool editConfiguration(Session &session, EditorSettings &settings, EditorFiles const &files) {
    auto screen = ftxui::ScreenInteractive::Fullscreen();
    screen.TrackMouse(true);
    screen.ForceHandleCtrlC(false);
    auto editor = std::make_shared<review::Editor>(session, settings, files, screen);
    screen.Loop(editor);
    return editor->applied();
}

} // namespace kcfg
