#pragma once

#include <kcfg/Plan.h>

#include <algorithm>
#include <array>
#include <charconv>

namespace kcfg::input {

using Text = std::string_view;

struct Lines {
    explicit Lines(Text const text) : remaining{text} {}

    std::optional<Text> next() {
        if (remaining.empty()) return std::nullopt;
        auto const end = remaining.find('\n');
        auto const line = remaining.substr(0, end);
        remaining.remove_prefix(end == Text::npos ? remaining.size() : end + 1);
        ++number;
        return line;
    }

    std::unexpected<std::string> error(Text const description) const {
        return std::unexpected{"line " + std::to_string(number) + ": " + std::string{description}};
    }

private:
    Text remaining;
    std::size_t number{};
};

template<std::size_t N>
std::optional<std::array<Text, N>> fields(Text rest) {
    std::array<Text, N> values{};
    for (auto &value : values) {
        auto const end = rest.find('\t');
        if ((end == Text::npos) != (&value == &values.back())) return std::nullopt;
        value = rest.substr(0, end);
        if (end != Text::npos) rest.remove_prefix(end + 1);
    }
    return values;
}

template<typename T>
std::optional<T> number(Text const field) {
    if (field.empty()) return std::nullopt;
    T value{};
    auto const end = field.data() + field.size();
    auto const parsed = std::from_chars(field.data(), end, value);
    if (parsed.ec != std::errc{} or parsed.ptr != end) return std::nullopt;
    return value;
}

inline bool identifierChar(char const c) {
    return (c >= 'a' and c <= 'z') or (c >= 'A' and c <= 'Z') or (c >= '0' and c <= '9') or c == '_';
}

inline bool symbolName(Text const name) {
    return name.starts_with("CONFIG_") and name.size() > 7 and std::ranges::all_of(name.substr(7), identifierChar);
}

inline bool cleanText(Text const text) {
    return std::ranges::none_of(text, [](unsigned char const c) {
        return (c < 32 and c != '\n' and c != '\t') or c == 127;
    });
}

inline Setting setting(Text const value) {
    if (value == "y") return Setting::yes;
    if (value == "m") return Setting::module;
    if (value == "n") return Setting::no;
    return Setting::other;
}

inline std::optional<bool> bit(Text const value) {
    if (value == "0") return false;
    if (value == "1") return true;
    return std::nullopt;
}

} // namespace kcfg::input
