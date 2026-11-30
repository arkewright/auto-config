#include "ReviewMotion.h"
#include "ReviewView.h"

#include <ftxui/dom/node.hpp>
#include <ftxui/screen/screen.hpp>

#include <algorithm>
#include <iostream>
#include <numeric>
#include <stdexcept>

namespace {
using namespace kcfg;
using namespace kcfg::review;

void require(bool condition, char const *description) {
    if (not condition) throw std::runtime_error{description};
}

struct Frame {
    std::string image;
    std::vector<std::optional<Target>> cells;
};

Frame render(View const &view, Dimensions size) {
    HitMap hits;
    ftxui::Screen screen(size.width, size.height);
    ftxui::Render(screen, drawEditor(view, size, hits));
    Frame frame{.image = screen.ToString(), .cells = {}};
    for (int y = 0; y < size.height; ++y)
        for (int x = 0; x < size.width; ++x) frame.cells.push_back(hits.at(x, y));
    return frame;
}

bool contains(Frame const &frame, Target target) {
    return std::ranges::find(frame.cells, std::optional{target}) != frame.cells.end();
}

void checkBindings() {
    for (auto const mode : {Mode::normal, Mode::search, Mode::command, Mode::edit, Mode::help, Mode::settings, Mode::discard, Mode::actions}) {
        for (auto const &group : keyGroups) if (group.modes & modeBit(mode)) {
            for (auto const &item : group.items) for (auto key : item.keys) if (not key.empty())
                require(shortcut(mode, key) == &item, "each advertised key dispatches its action in that mode");
        }
    }
    for (auto const &cmd : colonCommands) {
        require(std::ranges::count(colonCommands, cmd.name, &ColonCommand::name) == 1, "each command has one meaning");
        require(std::ranges::contains(commands, cmd.action, &Shortcut::action) or not cmd.label.empty(),
                "command-only actions have their own help text");
    }
}

void exercise() {
    using namespace std::chrono_literals;
    checkBindings();
    Highlight highlight;
    require(highlight.phase() == 1.F, "idle editor starts settled");
    highlight.restart(true);
    ftxui::animation::Params shortFrame{50ms}, finalFrame{1s};
    require(highlight.phase() == 0.F, "enabled motion starts a new transition");
    highlight.tick(shortFrame);
    auto const intermediate = highlight.phase();
    require(intermediate > 0.F and intermediate < 1.F, "focus advances between endpoints");
    highlight.tick(finalFrame);
    require(highlight.phase() == 1.F, "finite transition reaches rest");
    highlight.restart(true);
    highlight.restart(false);
    highlight.tick(shortFrame);
    require(highlight.phase() == 1.F, "turning off motion settles even an active transition");

    std::vector<Row> rows(80);
    std::vector<std::size_t> visible(rows.size());
    std::iota(visible.begin(), visible.end(), std::size_t{});
    for (auto i : visible) {
        rows[i].symbol = "CONFIG_DRIVER_" + std::to_string(i);
        rows[i].before = rows[i].current = Setting::yes;
        rows[i].reason = "used before workload";
        rows[i].editable = true;
    }
    View view{.mode = Mode::normal, .rows = rows, .visible = visible, .conflicts = {}, .cursor = 11, .first = 10,
              .changedCount = 0, .menuCursor = 0, .helpOffset = 0, .dirty = false, .changesOnly = false, .error = false,
              .awaitingG = false, .settings = {}, .filter = {}, .command = {}, .message = {}, .hover = {}, .phase = 1.F};
    ftxui::Terminal::SetColorSupport(ftxui::Terminal::TrueColor);
    for (auto size : {Dimensions{120, 36}, Dimensions{80, 24}, Dimensions{52, 16}, Dimensions{32, 12}}) {
        view.mode = Mode::normal;
        view.phase = 1.F;
        auto const settled = render(view, size);
        require(contains(settled, {Action::actions}) and contains(settled, {Action::help}), "actions and full shortcut guide stay reachable");
        if (size.width >= 80) for (auto const &item : commands)
            require(contains(settled, {item.action}), "regular layouts show every workspace command");
        auto const page = pageSize(size);
        require(page > 0 and page <= static_cast<std::size_t>(size.height), "bounded visible page");
        for (auto i : visible) {
            bool const onScreen = i >= view.first and i - view.first < page;
            require(contains(settled, {Action::row, i}) == onScreen, "each visible row selects its own symbol");
            require(contains(settled, {Action::editRow, i}) == onScreen, "each visible current value opens its own editor");
        }
        view.phase = 0.F;
        auto const start = render(view, size);
        view.phase = intermediate;
        auto const between = render(view, size);
        require(start.image != between.image and between.image != settled.image, "animation paints intermediate frames");
        require(start.cells == between.cells and between.cells == settled.cells, "animation never moves click targets");

        view.mode = Mode::settings;
        auto const settings = render(view, size);
        for (auto action : {Action::normalization, Action::animations, Action::back})
            require(contains(settings, {action}), "settings and return stay clickable after resize");
        require(not contains(settings, {Action::apply}) and not contains(settings, {Action::row, view.cursor}),
                "settings do not expose underlying actions");
    }
}
} // namespace

int main() {
    try { exercise(); }
    catch (std::exception const &error) { std::cerr << error.what() << '\n'; return 1; }
    return 0;
}
