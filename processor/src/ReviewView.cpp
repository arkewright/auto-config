#include "ReviewView.h"

#include <algorithm>
#include <utility>

namespace kcfg::review {
namespace {
using namespace ftxui;

struct Palette {
    Color ground{19, 25, 31}, surface{30, 41, 49}, control{48, 64, 73};
    Color ink{233, 240, 241}, muted{169, 186, 191}, accent{121, 226, 197}, warning{255, 170, 119};
    Color focus{32, 79, 80}, flash{55, 116, 110};
};

Palette const &palette() {
    static Palette const colors;
    return colors;
}

struct Frame {
    View const &view;
    Dimensions size;
    HitMap *hits; // Null for the passive backdrop under a dialog.
};

Decorator hit(Frame const &f, Action action, std::size_t row = 0) {
    return f.hits ? f.hits->bind(action, row) : Decorator{nothing};
}

bool hot(Frame const &f, Action action, std::size_t row = 0) {
    return f.hits and f.view.hover == Target{action, row};
}

Color focusColor(View const &v) {
    return Color::Interpolate(v.phase, palette().flash, palette().focus);
}

Element beat(View const &v) {
    return text(v.phase < 0.33F ? " ▉ " : v.phase < 0.72F ? " ▋ " : " ▎ ") | color(palette().accent);
}

bool sideBySide(Dimensions s) { return s.width >= 100 and s.height >= 16; }
bool summaryVisible(Dimensions s) { return s.height >= 10; }
int stackedHeight(Dimensions s) { return sideBySide(s) or s.height < 13 ? 0 : s.height >= 15 ? 3 : 2; }
int statusHeight(Dimensions s) { return s.height >= 13 ? 2 : 1; }
int inspectorWidth(Dimensions s) { return std::min(45, s.width / 3); }
int dialogWidth(Dimensions s) { return std::clamp(s.width, 1, 70); }

Row const *current(View const &v) {
    return v.cursor < v.visible.size() ? &v.rows[v.visible[v.cursor]] : nullptr;
}

std::string value(Row const &r, Setting setting) {
    return setting == Setting::other ? r.originalText : std::string{settingText(setting)};
}

Element chip(Frame const &f, Action action, std::string const &label, bool active = false) {
    auto body = text(" " + label + " ") | bold;
    if (hot(f, action)) body |= underlined;
    return std::move(body) | color(active ? palette().ground : palette().ink)
        | bgcolor(active ? palette().accent : hot(f, action) ? palette().focus : palette().control) | hit(f, action);
}

Element title(Frame const &f) {
    return hbox({beat(f.view), text("Kernel configuration editor") | bold | xflex,
        text(f.view.dirty ? "● Unsaved draft " : "○ Clean ") | color(f.view.dirty ? palette().warning : palette().muted)})
        | bgcolor(palette().surface);
}

Element toolbar(Frame const &f) {
    Elements bar{chip(f, Action::actions, "Actions")};
    int room = f.size.width - 9;
    auto add = [&](Action action, std::string const &label) {
        int const width = static_cast<int>(label.size()) + 3;
        if (width > room) return;
        room -= width;
        bar.push_back(text(" "));
        bar.push_back(chip(f, action, label, action == Action::apply));
    };
    add(Action::search, "/ Find");
    if (f.size.width >= 68) add(Action::edit, "i Edit");
    if (f.size.width >= 60) add(Action::analyze, "a Analyze");
    add(Action::save, "s Save");
    add(Action::apply, "A Apply");
    if (f.size.width >= 88) add(Action::undo, "u Undo");
    add(Action::settings, "S Settings");
    add(Action::help, "? Help");
    return hbox(std::move(bar));
}

Element summary(Frame const &f) {
    auto const &v = f.view;
    auto const cursor = v.visible.empty() ? 0 : v.cursor + 1;
    return hbox({text(" " + std::to_string(cursor) + "/" + std::to_string(v.visible.size()) + " shown   "),
        text(std::to_string(v.changedCount) + (v.changesOnly ? " changed only" : " changed")) |
            (v.changesOnly ? bold : nothing) | hit(f, Action::changes), text("   "),
        text(std::to_string(v.conflicts.size()) + " conflicts") | color(v.conflicts.empty() ? palette().muted : palette().warning) |
            hit(f, Action::conflict), text(v.filter.empty() ? "" : "   /" + std::string{v.filter}) | xflex}) | color(palette().muted);
}

Element cell(std::string label, int width) { return text(std::move(label)) | size(WIDTH, EQUAL, width); }

Element option(Frame const &f, std::size_t position, int width) {
    auto const index = f.view.visible[position];
    auto const &r = f.view.rows[index];
    bool const selected = position == f.view.cursor, changed = r.before != r.current;
    auto bindRow = hit(f, Action::row, index);
    auto now = cell(value(r, r.current), width);
    if (changed) now |= bold | color(palette().accent);
    if (hot(f, Action::editRow, index)) now |= underlined;
    auto line = hbox({text(selected ? "> " : "  ") | bold, text(changed ? "* " : "  ") | color(palette().accent),
        cell(value(r, r.before), width), std::move(now) | hit(f, Action::editRow, index), text(r.symbol) | xflex,
        text(r.locked ? " LOCK " : r.late ? " LATE " : "") | color(r.locked ? palette().warning : palette().accent)});
    if (selected) line |= bold | bgcolor(focusColor(f.view));
    else if (hot(f, Action::row, index) or hot(f, Action::editRow, index)) line |= bgcolor(palette().surface);
    return std::move(line) | bindRow;
}

Element options(Frame const &f) {
    auto const &v = f.view;
    auto bindList = hit(f, Action::list);
    constexpr int width = 9;
    Elements lines{hbox({text("    "), cell("Original", width), cell("Current", width), text("Option")}) |
        color(palette().muted) | bgcolor(palette().surface)};
    if (v.visible.empty()) lines.push_back(text("  No matching options"));
    auto const end = std::min(v.visible.size(), v.first + pageSize(f.size));
    for (auto i = v.first; i < end; ++i) lines.push_back(option(f, i, width));
    lines.push_back(filler());
    return vbox(std::move(lines)) | bindList;
}

std::string observation(Row const &r) {
    auto const &e = r.evidence;
    if (e.total == 0) return "Outside observation scope";
    return "boot=" + std::to_string(e.hits.boot) + "  workload=" + std::to_string(e.hits.workload) +
           "  init=" + std::to_string(e.hits.init);
}

// Symbols are ASCII identifiers. Break them between cells rather than hiding the suffix in a narrow panel.
Element symbolLines(std::string_view symbol, int columns, int maxLines) {
    auto const width = static_cast<std::size_t>(std::max(1, columns));
    Elements lines;
    while (not symbol.empty()) {
        if (--maxLines == 0 and symbol.size() > width) {
            lines.push_back(text(std::string{symbol.substr(0, width - 1)} + "…"));
            break;
        }
        auto const part = symbol.substr(0, width);
        lines.push_back(text(std::string{part}));
        symbol.remove_prefix(part.size());
    }
    return vbox(std::move(lines)) | bold;
}

Element inspector(Frame const &f) {
    auto const *r = current(f.view);
    Elements body{text("Option details") | bold | color(palette().accent), text("")};
    if (r) {
        body.push_back(symbolLines(r->symbol, inspectorWidth(f.size) - 2, 4));
        body.push_back(text("Original " + value(*r, r->before) + "  →  Current " + value(*r, r->current)));
        body.push_back(text(""));
        body.push_back(text(r->locked ? "Decision  ·  LOCK" : r->late ? "Decision  ·  LATE" : "Decision") | bold);
        body.push_back(paragraph(r->reason));
        if (not r->editable) body.push_back(text("Read only") | color(palette().muted));
        body.push_back(text(""));
        body.push_back(text("Runtime evidence") | bold);
        body.push_back(paragraph(observation(*r)));
        if (r->evidence.total) body.push_back(text("Coverage  " + std::to_string(r->evidence.covered) + "/" +
                                                   std::to_string(r->evidence.total) + " source files"));
        if (not r->module.empty() and r->module != "-") body.push_back(text("Module    " + r->module));
    } else body.push_back(paragraph("Clear the filter to inspect an option."));
    body.push_back(filler());
    return hbox({text(" "), vbox(std::move(body)) | xflex, text(" ")}) | bgcolor(palette().surface);
}

Element stackedInspector(Frame const &f, int height) {
    auto const *r = current(f.view);
    Elements lines;
    if (height == 3) lines.push_back(text(r ? "  " + r->symbol : "  Option details") | bold | color(palette().accent));
    lines.push_back(text(r ? "  " + r->reason : "  Clear the filter to inspect an option."));
    auto evidence = r ? "  " + observation(*r) : "";
    if (r and r->evidence.total) evidence += "  covered=" + std::to_string(r->evidence.covered) + "/" + std::to_string(r->evidence.total);
    lines.push_back(text(std::move(evidence)) | color(palette().muted));
    return vbox(std::move(lines)) | size(HEIGHT, EQUAL, height) | bgcolor(palette().surface);
}

Element status(Frame const &f) {
    auto const &v = f.view;
    bool const conflict = v.message.empty() and not v.conflicts.empty();
    std::string note{v.message};
    if (v.awaitingG) note = "Press g again for the first option";
    else if (conflict) note = "Conflict: " + v.conflicts.front().message;
    else if (note.empty()) note = f.size.width >= 76 ? "Click Current to edit  ·  j/k move  ·  S settings  ·  ? help" : "Click Current to edit  ·  ? help";
    auto content = paragraph(note) | xflex;
    return hbox({text(v.error or conflict ? " ! " : " · ") | bold, std::move(content)}) |
        color(v.error or conflict ? palette().warning : palette().muted) | size(HEIGHT, EQUAL, statusHeight(f.size));
}

Element workspace(Frame const &f) {
    Elements body{title(f), toolbar(f)};
    if (summaryVisible(f.size)) body.push_back(summary(f));
    auto table = options(f);
    if (sideBySide(f.size)) {
        table = hbox({std::move(table) | xflex, separator() | color(palette().control),
            inspector(f) | size(WIDTH, EQUAL, inspectorWidth(f.size))});
    }
    body.push_back(std::move(table) | yflex);
    if (int const height = stackedHeight(f.size)) body.push_back(stackedInspector(f, height));
    body.push_back(status(f));
    return vbox(std::move(body));
}

constexpr std::array helpLines{
    "Browse", "  j/k or arrows    Move down/up", "  gg / G           First / last option",
    "  Ctrl-d / Ctrl-u  Half page down/up", "  PgDn / PgUp      Page down/up (Ctrl-f/b)",
    "  /name Enter      Filter options; Esc cancels", "  n / N            Next / previous match",
    "  d / c            Changes only / next conflict", "  Esc              Clear search",
    "Edit", "  i, then y/m/n    Edit current value", "  r / u            Release choice / undo",
    "  a                Analyze runtime evidence", "  * changed   LOCK forced   LATE deferred",
    "Workspace", "  S or :settings   Open settings", "  s or :w          Save draft and stay",
    "  A or :wq         Apply and exit on success", "  q or :q          Quit; :q! discards edits",
    "  Space            Open actions", "Mouse", "  Click a row      Select an option",
    "  Click Current    Open value choices", "  Wheel            Scroll the list or help",
};

Element buttons(Elements items) {
    Elements strip;
    for (auto &item : items) {
        if (not strip.empty()) strip.push_back(text(" "));
        strip.push_back(std::move(item));
    }
    return hbox(std::move(strip));
}

Element back(Frame const &f) { return chip(f, Action::back, "Esc Back"); }

Element menuRow(Frame const &f, Action action, std::string label, bool selected) {
    auto item = text((selected ? "> " : "  ") + label);
    if (selected) item |= bold | bgcolor(focusColor(f.view));
    if (hot(f, action)) item |= underlined | bgcolor(palette().control);
    return std::move(item) | hit(f, action);
}

Element dialog(Frame const &f, std::string caption, Elements content) {
    content.insert(content.begin(), hbox({beat(f.view), text(std::move(caption)) | bold}));
    auto body = hbox({text(" "), vbox(std::move(content)) | xflex, text(" ")});
    return std::move(body) | borderStyled(ROUNDED, Color::Interpolate(f.view.phase, palette().accent, palette().muted)) |
        size(WIDTH, EQUAL, dialogWidth(f.size)) | color(palette().ink) | bgcolor(palette().surface) | clear_under | center;
}

Element help(Frame const &f) {
    auto const count = helpPageSize(f.size);
    auto const first = std::min(f.view.helpOffset, helpLines.size() - std::min(count, helpLines.size()));
    Elements lines;
    for (auto i = first; i < std::min(first + count, helpLines.size()); ++i) {
        auto const label = std::string_view{helpLines[i]};
        auto line = text(std::string{label});
        if (not label.starts_with(' ')) line |= bold | color(palette().accent);
        lines.push_back(std::move(line));
    }
    return dialog(f, "Configuration editor help", {vbox(std::move(lines)) | hit(f, Action::list),
        buttons({chip(f, Action::helpUp, "k Up"), chip(f, Action::helpDown, "j Down"), back(f)})});
}

Element actions(Frame const &f) {
    // A short, wide palette keeps every command clickable even in a 52×16 terminal.
    std::size_t const columns = f.size.width >= 35 ? 2 : 1;
    auto const rows = (commands.size() + columns - 1) / columns;
    int const columnWidth = std::max(1, (dialogWidth(f.size) - 4) / static_cast<int>(columns));
    auto const count = std::min(rows, static_cast<std::size_t>(std::max(1, f.size.height - 6)));
    auto const first = std::min(f.view.menuCursor % rows / count * count, rows - count);
    Elements lines;
    for (auto i = first; i < first + count; ++i) {
        Elements entries;
        for (std::size_t col = 0; col < columns; ++col) {
            auto const index = col * rows + i;
            if (index >= commands.size()) { entries.push_back(filler()); continue; }
            auto const &cmd = commands[index];
            entries.push_back(menuRow(f, cmd.action, std::string{cmd.key} + "  " + std::string{cmd.label}, index == f.view.menuCursor) |
                              size(WIDTH, EQUAL, columnWidth));
        }
        lines.push_back(hbox(std::move(entries)));
    }
    lines.push_back(buttons({back(f)}));
    return dialog(f, "Actions", std::move(lines));
}

Element settings(Frame const &f) {
    auto const &v = f.view;
    Elements body{menuRow(f, Action::normalization, v.settings.checkNormalization ? "Check normalization: On" : "Check normalization: Off", v.menuCursor == 0),
        menuRow(f, Action::animations, v.settings.animations ? "Animations: On" : "Animations: Off", v.menuCursor == 1)};
    if (f.size.height >= 13) {
        body.push_back(paragraph(v.menuCursor == 0 ? "Compare current values with native olddefconfig before applying." :
                                                    "Briefly highlight changes in selection and open panels."));
        body.push_back(text("Settings save immediately for this workspace.") | color(palette().muted));
    }
    if (not v.message.empty()) body.push_back(paragraph(std::string{v.message}) | yframe |
        size(HEIGHT, LESS_THAN, std::clamp(f.size.height - 11, 1, 4)) | color(v.error ? palette().warning : palette().accent));
    body.push_back(buttons({back(f), text("Space/Enter toggles") | color(palette().muted)}));
    return dialog(f, "Workspace settings", std::move(body));
}

Element editing(Frame const &f) {
    auto const *r = current(f.view);
    Elements body{(r ? symbolLines(r->symbol, dialogWidth(f.size) - 4, std::max(1, f.size.height - 8)) : text("No matching options")) |
                  color(palette().accent)};
    if (r) body.push_back(text("Original " + value(*r, r->before) + "  →  Current " + value(*r, r->current)));
    body.push_back(buttons({chip(f, Action::yes, "y Built-in"), chip(f, Action::module, "m Module"), chip(f, Action::no, "n Disabled")}));
    body.push_back(buttons({back(f)}));
    return dialog(f, "Edit value", std::move(body));
}

Element input(Frame const &f) {
    bool const find = f.view.mode == Mode::search;
    auto buffer = find ? f.view.filter : f.view.command;
    auto const limit = static_cast<std::size_t>(std::max(1, std::min(f.size.width, 70) - 10));
    if (buffer.size() > limit) buffer.remove_prefix(buffer.size() - limit);
    Elements body{hbox({text(find ? " / " : " : ") | color(palette().accent), text(std::string{buffer}), text("▏") | bold}) | bgcolor(palette().ground)};
    if (find) body.push_back(text(std::to_string(f.view.visible.size()) + " matching options"));
    body.push_back(buttons({chip(f, Action::accept, find ? "Enter Find" : "Enter Run", true), back(f)}));
    return dialog(f, find ? "Find options" : "Editor command", std::move(body));
}

Element panel(Frame const &f) {
    switch (f.view.mode) {
    case Mode::actions: return actions(f);
    case Mode::settings: return settings(f);
    case Mode::edit: return editing(f);
    case Mode::help: return help(f);
    case Mode::search: case Mode::command: return input(f);
    case Mode::discard: return dialog(f, "Discard unsaved edits?", {text("  Quit without saving these edits."),
        buttons({back(f), chip(f, Action::discard, "y Discard")})});
    case Mode::normal: break;
    }
    std::unreachable();
}

} // namespace

std::size_t pageSize(Dimensions s) {
    int const chrome = 3 + int(summaryVisible(s)) + stackedHeight(s) + statusHeight(s); // title, tools and column headings
    return static_cast<std::size_t>(std::max(1, s.height - chrome));
}

std::size_t helpLineCount() { return helpLines.size(); }
std::size_t helpPageSize(Dimensions s) { return static_cast<std::size_t>(std::max(1, s.height - 6)); }

ftxui::Element drawEditor(View const &view, Dimensions size, HitMap &hits) {
    bool const modal = view.mode != Mode::normal;
    auto page = workspace({view, size, modal ? nullptr : &hits});
    if (modal) page = ftxui::dbox({std::move(page) | ftxui::dim, panel({view, size, &hits})});
    return std::move(page) | ftxui::color(palette().ink) | ftxui::bgcolor(palette().ground);
}

} // namespace kcfg::review
