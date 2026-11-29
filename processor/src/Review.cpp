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
        auto const last = helpLineCount() - std::min(helpLineCount(), helpPageSize(terminalSize()));
        helpOffset = advance(helpOffset, last, step, down);
    }

    void enterCommand() {
        mode = Mode::normal;
        if (command == "w") return perform({Action::save});
        if (command == "wq" or command == "apply") return perform({Action::apply});
        if (command == "q") return perform({Action::quit});
        if (command == "q!") { screen.Exit(); return; }
        if (command == "analyze") return perform({Action::analyze});
        if (command == "undo") return perform({Action::undo});
        if (command == "help") return perform({Action::help});
        if (command == "settings") return perform({Action::settings});
        tell("Unknown command: " + command, true);
    }

    void perform(Target target) {
        awaitingG = false;
        if (mode == Mode::actions) mode = Mode::normal;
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
        case Action::accept: if (mode == Mode::command) enterCommand(); else mode = Mode::normal; break;
        }
    }

    Element OnRender() override {
        auto const size = terminalSize();
        if (size.width != frameSize.width or size.height != frameSize.height) invalidatePointer();
        fitViewport(pageSize(size));
        auto const count = helpLineCount();
        helpOffset = std::min(helpOffset, count - std::min(count, helpPageSize(size)));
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

    bool input(Event const &event) {
        if (event == Event::Escape) { perform({Action::back}); return true; }
        if (event == Event::Return) { perform({Action::accept}); return true; }
        bool const searching = mode == Mode::search;
        auto &buffer = searching ? filter : command;
        if (event == Event::Backspace) { if (not buffer.empty()) buffer.pop_back(); }
        else if (event == Event::CtrlU) buffer.clear();
        else if (event.is_character() and std::ranges::all_of(event.input(), [](char c) { return c >= ' ' and c <= '~'; }))
            buffer += event.input();
        else return false;
        if (searching) filterRows(previousRow);
        return true;
    }

    bool key(Event const &event) {
        if (event == Event::CtrlC) { perform({Action::quit}); return true; }
        if (mode == Mode::search or mode == Mode::command) return input(event);
        if (mode != Mode::normal) {
            bool const up = event == Event::k or event == Event::ArrowUp;
            bool const down = event == Event::j or event == Event::ArrowDown;
            if (event == Event::Escape or ((mode == Mode::help or mode == Mode::settings or mode == Mode::actions) and event == Event::q))
                perform({Action::back});
            else if (mode == Mode::edit) {
                if (event == Event::y) perform({Action::yes});
                else if (event == Event::m) perform({Action::module});
                else if (event == Event::n) perform({Action::no});
            } else if (mode == Mode::discard) {
                if (event == Event::y) perform({Action::discard});
                else if (event == Event::n) perform({Action::back});
            } else if (mode == Mode::help) {
                if (event == Event::Character('?')) perform({Action::back});
                else if (up or down) moveHelp(down, 1);
            } else if (mode == Mode::actions or mode == Mode::settings) {
                if (up or down) menuCursor = advance(menuCursor, mode == Mode::settings ? 1 : commands.size() - 1, 1, down);
                else if (event == Event::Return or event == Event::Character(' '))
                    perform({mode == Mode::actions ? commands[menuCursor].action : menuCursor == 0 ? Action::normalization : Action::animations});
            }
            return true;
        }
        if (event == Event::g) {
            if (awaitingG) cursor = 0;
            awaitingG = not awaitingG;
            return true;
        }
        awaitingG = false;
        for (auto const &item : commands) {
            if (event.input() == item.key) { perform({item.action}); return true; }
        }
        if (event == Event::Character(' ')) perform({Action::actions});
        else if (event == Event::Escape) { auto anchor = rowIndex(); filter.clear(); filterRows(anchor); tell(""); }
        else if (visible.empty()) return false;
        else if (event == Event::Return) perform({Action::edit});
        else if (event == Event::n or event == Event::N) {
            if (filter.empty()) tell("Use / to search first");
            else cursor = (cursor + (event == Event::n ? 1 : visible.size() - 1)) % visible.size();
        } else if (event == Event::G or event == Event::End or event.input() == "\x1b[4~") cursor = visible.size() - 1;
        else if (event == Event::Home or event.input() == "\x1b[1~") cursor = 0;
        else {
            auto const page = pageSize(terminalSize());
            bool const down = event == Event::j or event == Event::ArrowDown or event == Event::PageDown or event == Event::CtrlF or event == Event::CtrlD;
            bool const up = event == Event::k or event == Event::ArrowUp or event == Event::PageUp or event == Event::CtrlB or event == Event::CtrlU;
            if (not up and not down) return false;
            auto const step = event == Event::CtrlD or event == Event::CtrlU ? std::max<std::size_t>(1, page / 2) :
                event == Event::PageDown or event == Event::PageUp or event == Event::CtrlF or event == Event::CtrlB ? page : 1;
            cursor = advance(cursor, visible.size() - 1, step, down);
        }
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
