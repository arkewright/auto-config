#pragma once

#include <kcfg/Plan.h>

namespace kcfg {

Result<Baseline> parseConfig(std::string_view text);
std::optional<std::string_view> assignedValue(Baseline const &config, std::string const &name);
std::string renderConfig(Baseline const &config, Opinions const &edits);

} // namespace kcfg
