#include "NativeReview.h"

#include <ftxui/component/component.hpp>
#include <ftxui/component/event.hpp>
#include <ftxui/component/screen_interactive.hpp>
#include <ftxui/screen/string.hpp>

#include <algorithm>
#include <deque>
#include <variant>

namespace kcfg {
namespace {
using namespace ftxui;

enum class Page { browse, search, details, discard };
using Target = std::variant<Event, std::size_t>;
struct Control {
    Target target;
    Box box;
};

std::string nextValue(NativeRow const &row) {
    return row.pending ? std::string{settingText(*row.pending)} : row.submitted;
}

std::string outcome(NativeRow const &row) {
    if (row.effective != row.submitted) return "olddefconfig changed the request";
    if (row.effective != row.analysis) return "Review edit took effect";
    return {};
}

std::string observations(NativeRow const &row) {
    auto const &e = row.evidence;
    if (not row.reported) return "No saved observation for this option";
    if (not e.total) return e.incomplete ? "Incomplete coverage; no observed compilation units" : "No observed compilation units";
    return "boot=" + std::to_string(e.hits.boot) + "  workload=" + std::to_string(e.hits.workload) +
        "  init=" + std::to_string(e.hits.init) + "  |  coverage " + std::to_string(e.covered) + "/" +
        std::to_string(e.total) + (e.incomplete ? " (incomplete)" : "");
}

bool containsFolded(std::string_view name, std::string_view term) {
    auto fold = [](char c) { return 'a' <= c and c <= 'z' ? c - ('a' - 'A') : int(c); };
    return term.empty() or std::search(name.begin(), name.end(), term.begin(), term.end(),
                                      [&](char a, char b) { return fold(a) == fold(b); }) != name.end();
}

class NativeScreen final : public ComponentBase {
public:
    NativeScreen(NativeReview &model_, ScreenInteractive &screen_) : model{model_}, screen{screen_} {
        InputOption options;
        options.multiline = false;
        options.on_change = [&] { filter(); };
        input = Input(&query, "option name", options);
        Add(input);
        filter();
    }

    ReviewAction action() const { return result; }

private:
    NativeReview &model;
    ScreenInteractive &screen;
    ReviewAction result{ReviewAction::close};
    Page page{Page::browse};
    Component input;
    std::string query, status;
    bool differencesOnly{true};
    std::vector<std::size_t> visible;
    std::size_t cursor{}, detailLine{}, detailMax{};
    std::deque<Control> controls; // reflect() binds to a stable box until this frame has been painted.
    std::optional<Target> pressed;
    Box listBox;
    bool frameCurrent{};

    void filter() {
        visible.clear();
        auto rows = model.rows();
        for (std::size_t i{}; i < rows.size(); ++i) {
            if (page != Page::search and query.empty() and differencesOnly and not rows[i].different) continue;
            if (containsFolded(rows[i].symbol, query)) visible.push_back(i);
        }
        cursor = 0;
    }

    Element target(Element element, Target action) {
        auto &slot = controls.emplace_back(Control{std::move(action), {.x_min = 1, .x_max = 0}});
        return std::move(element) | reflect(slot.box);
    }

    Element button(Event key, std::string label) {
        return target(text("[" + label + "]") | color(Color::CyanLight), std::move(key));
    }

    void finish(ReviewAction choice) { result = choice; screen.Exit(); }

    Element list(int height, bool compact) {
        if (visible.empty()) return text(query.empty() and differencesOnly and page != Page::search ?
            "No differences to review" : "No matching options") | yflex;
        auto const reach = static_cast<std::size_t>(std::max(1, height));
        Elements items;
        // Only render the neighbourhood that can reach the viewport, even in the all-options view.
        for (auto i = cursor - std::min(cursor, reach); i < std::min(visible.size(), cursor + reach + 1); ++i) {
            auto const &row = model.rows()[visible[i]];
            auto cell = [&](std::string value) { return text(std::move(value)) | size(WIDTH, EQUAL, compact ? 5 : 11); };
            auto line = hbox({text(i == cursor ? "> " : "  "), cell(row.analysis), cell(row.effective),
                              text(row.pending ? "* " : "  "), text(row.symbol) | xflex});
            if (i == cursor) line = std::move(line) | inverted | focus;
            items.push_back(target(std::move(line), i));
        }
        return vbox(std::move(items)) | yframe | yflex | reflect(listBox);
    }

    Element details(int width, int height) {
        auto const &row = model.rows()[visible[cursor]];
        std::vector<std::string> lines;
        auto wrap = [&](std::string const &value) {
            // Long option names and quoted scalar values need wrapping even when they contain no spaces.
            auto glyphs = Utf8ToGlyphs(value);
            std::string line;
            int used{};
            for (auto const &glyph : glyphs) {
                if (glyph.empty()) continue; // FTXUI's continuation cell for a double-width glyph.
                auto const cells = string_width(glyph);
                if (used and used + cells > width) { lines.push_back(std::move(line)); line.clear(); used = 0; }
                line += glyph; used += cells;
            }
            lines.push_back(std::move(line));
        };
        wrap(row.symbol);
        wrap("Analysis: " + row.analysis); wrap("Submitted: " + row.submitted);
        wrap("Effective: " + row.effective); wrap("Next request: " + nextValue(row));
        if (row.different) wrap(outcome(row));
        if (not row.authority.empty()) wrap("Analysis decision: " + row.authority);
        wrap(observations(row));
        if (not row.reason.empty()) wrap(row.reason);
        auto const count = std::min(lines.size(), static_cast<std::size_t>(std::max(1, height - 2)));
        detailMax = lines.size() - count;
        detailLine = std::min(detailLine, detailMax);
        Elements body{text("Option details") | bold};
        for (auto i = detailLine; i < detailLine + count; ++i) body.push_back(text(std::move(lines[i])));
        body.push_back(filler());
        body.push_back(hbox({button(Event::k, "k Up"), button(Event::j, "j Down"), button(Event::Escape, "Esc Back")}));
        return vbox(std::move(body));
    }

    Element OnRender() override {
        controls.clear();
        frameCurrent = true;
        auto const dim = Terminal::Size();
        bool const compact = dim.dimx < 65;
        if (page == Page::details) return details(dim.dimx, dim.dimy);
        if (page == Page::discard) return vbox({text("Discard staged review edits?") | bold,
            paragraph("The last native configuration stays available."),
            hbox({button(Event::n, "n Keep editing"), button(Event::y, "y Discard")})}) | center;

        auto const n = model.differenceCount();
        Elements body{text("Native configuration review") | bold | color(Color::CyanLight),
            text(std::to_string(n) + (n == 1 ? " difference" : " differences") + "  |  " +
                 std::to_string(model.pendingCount()) + " staged")};
        if (page == Page::search) {
            body.push_back(hbox({text("Find in all options: "), input->Render() | xflex}));
            body.push_back(hbox({button(Event::Return, "Enter Select"), button(Event::Escape, "Esc Clear")}));
        } else {
            Elements nav{button(Event::Character('/'), "/ Find"),
                button(Event::d, differencesOnly and query.empty() ? "d All" : "d Diffs"), button(Event::i, "i Details")};
            if (not query.empty()) nav.push_back(button(Event::Escape, "Esc Clear: " + query));
            nav.push_back(text(compact ? " j/k ↑/↓ PgUp/PgDn" : "  j/k or arrows: move   PgUp/PgDn: page") | ftxui::dim);
            body.push_back(hflow(std::move(nav)));
        }
        body.push_back(text(compact ? "  Plan Eff.   Option" : "  Analysis   Effective    Option") | bold);
        body.push_back(list(dim.dimy, compact));
        if (page == Page::search) return vbox(std::move(body));
        if (not visible.empty()) {
            auto const &row = model.rows()[visible[cursor]];
            if (dim.dimy >= 16) {
                body.push_back(separator());
                auto heading = row.symbol;
                if (not row.authority.empty()) heading += "  |  " + row.authority;
                if (row.different) heading += "  |  " + outcome(row);
                body.push_back(text(std::move(heading)) | bold);
                body.push_back(text("Analysis: " + row.analysis + "   Submitted: " + row.submitted +
                                    "   Effective: " + row.effective + "   Next request: " + nextValue(row)));
                body.push_back(text(observations(row)));
                if (not row.reason.empty()) body.push_back(text(row.reason) | ftxui::dim);
            }
            if (row.authority == "forced") body.push_back(text("Value locked by forced opinion"));
            else if (not row.editable) body.push_back(text("Read-only value"));
            else {
                Elements actions{button(Event::y, "y Built-in"), button(Event::n, "n Off")};
                if (row.tristate) actions.insert(actions.begin() + 1, button(Event::m, "m Module"));
                if (row.pending) actions.push_back(button(Event::u, "u Clear edit"));
                body.push_back(hflow(std::move(actions)));
            }
        }
        if (not status.empty()) body.push_back(text(status) | color(Color::YellowLight));
        else if (dim.dimy >= 18) body.push_back(text(model.pendingCount() ?
            "Build normalizes staged edits once, then compiles." : "Build uses the effective configuration, including remaining differences.") | ftxui::dim);
        body.push_back(hflow({button(Event::R, "R olddefconfig"), button(Event::B, "B Build"), button(Event::q, "q Quit")}));
        return vbox(std::move(body));
    }

    void move(bool down, std::size_t steps) {
        auto &at = page == Page::details ? detailLine : cursor;
        auto const last = page == Page::details ? detailMax : visible.empty() ? 0 : visible.size() - 1;
        at = down ? at + std::min(last - at, steps) : at - std::min(at, steps);
        status.clear();
    }

    void key(Event event) {
        if (page == Page::discard) {
            if (event == Event::y) finish(ReviewAction::close);
            if (event == Event::n or event == Event::Escape) page = Page::browse;
            return;
        }
        if (event == Event::CtrlC or (page == Page::browse and event == Event::q)) {
            if (model.pendingCount()) page = Page::discard;
            else finish(ReviewAction::close);
            return;
        }
        if (page == Page::search) {
            if (event == Event::Return) {
                page = Page::browse;
                if (query.empty()) differencesOnly = false;
            } else if (event == Event::Escape) {
                page = Page::browse; query.clear(); filter();
            } else input->OnEvent(std::move(event));
            return;
        }
        auto const step = static_cast<std::size_t>(std::max(1, listBox.y_max - listBox.y_min + 1));
        if (event == Event::ArrowUp or event == Event::k) return move(false, 1);
        if (event == Event::ArrowDown or event == Event::j) return move(true, 1);
        if (event == Event::PageUp or event == Event::PageDown) return move(event == Event::PageDown, step);
        if (page == Page::details) {
            if (event == Event::Escape or event == Event::q or event == Event::i) page = Page::browse;
            return;
        }
        status.clear();
        if (event == Event::R) return finish(ReviewAction::repeat);
        if (event == Event::B) return finish(ReviewAction::build);
        if (event == Event::Character('/')) { page = Page::search; query.clear(); input->TakeFocus(); filter(); }
        else if (event == Event::d) { differencesOnly = not query.empty() or not differencesOnly; query.clear(); filter(); }
        else if (event == Event::Escape) { query.clear(); filter(); }
        else if (not visible.empty()) {
            auto const &row = model.rows()[visible[cursor]];
            if (event == Event::i) { page = Page::details; detailLine = 0; }
            else if (event == Event::y or event == Event::m or event == Event::n or event == Event::u) {
                std::optional<Setting> value;
                if (event != Event::u) value = event == Event::y ? Setting::yes : event == Event::m ? Setting::module : Setting::no;
                auto ok = model.set(row.symbol, value);
                if (not ok) status = std::move(ok).error();
                else if (value and not row.pending and row.submitted != row.effective)
                    status = "Already requested " + row.submitted + "; use / Find to edit a prerequisite.";
            }
        }
    }

    bool OnEvent(Event event) override {
        if (not event.is_mouse()) {
            frameCurrent = false; pressed.reset(); key(std::move(event)); return true;
        }
        if (not frameCurrent) return true;
        auto const mouse = event.mouse();
        if (mouse.button == Mouse::WheelDown or mouse.button == Mouse::WheelUp) {
            if (mouse.motion == Mouse::Pressed and (page == Page::details or (page == Page::browse and listBox.Contain(mouse.x, mouse.y))))
                move(mouse.button == Mouse::WheelDown, 3);
            return true;
        }
        auto hit = std::ranges::find_if(controls, [&](Control const &area) { return area.box.Contain(mouse.x, mouse.y); });
        if (mouse.button == Mouse::Left and mouse.motion == Mouse::Pressed)
            pressed = hit == controls.end() ? std::nullopt : std::optional{hit->target};
        else if (mouse.motion == Mouse::Released) {
            if (pressed and hit != controls.end() and *pressed == hit->target) {
                frameCurrent = false;
                if (auto shortcut = std::get_if<Event>(&*pressed)) key(*shortcut);
                else {
                    cursor = std::get<std::size_t>(*pressed); status.clear();
                    if (page == Page::search) key(Event::Return);
                }
            }
            pressed.reset();
        }
        return true;
    }

};

} // namespace

ReviewAction showNativeReview(NativeReview &review) {
    auto screen = ftxui::ScreenInteractive::Fullscreen();
    screen.TrackMouse(true);
    screen.ForceHandleCtrlC(false);
    auto view = std::make_shared<NativeScreen>(review, screen);
    screen.Loop(view);
    return view->action();
}

} // namespace kcfg
