cmake_minimum_required(VERSION 3.25)
project(kcfg_processor LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 26)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(PROJECT_IS_TOP_LEVEL)
  include(CTest)
endif()

set(FTXUI_SOURCE_DIR "" CACHE PATH "Local FTXUI checkout (otherwise use installed package)")
if(NOT TARGET ftxui::component)
  if(FTXUI_SOURCE_DIR)
    set(CMAKE_POLICY_DEFAULT_CMP0077 NEW)
    set(FTXUI_ENABLE_INSTALL OFF)
    set(FTXUI_QUIET ON)
    add_subdirectory("${FTXUI_SOURCE_DIR}" "${CMAKE_CURRENT_BINARY_DIR}/ftxui" EXCLUDE_FROM_ALL)
  else()
    find_package(ftxui CONFIG REQUIRED)
  endif()
endif()

add_library(kcfg_plan_core OBJECT src/ConfigFile.cpp src/Inputs.cpp src/Graph.cpp src/Decision.cpp src/Session.cpp
  src/NativeReview.cpp)
target_include_directories(kcfg_plan_core PUBLIC include)
add_library(kcfg_review OBJECT src/Review.cpp src/ReviewView.cpp src/HitMap.cpp src/NativeReviewView.cpp)
target_link_libraries(kcfg_review PUBLIC kcfg_plan_core ftxui::component)
add_executable(kcfg-plan src/main.cpp src/Storage.cpp)
target_link_libraries(kcfg-plan PRIVATE kcfg_plan_core kcfg_review)
foreach(target IN ITEMS kcfg_plan_core kcfg_review kcfg-plan)
  if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Wconversion
      -Wsign-compare -Wold-style-cast -Wnon-virtual-dtor -Werror=return-type)
  endif()
endforeach()

if(BUILD_TESTING)
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  add_executable(kcfg-session-test tests/session.cpp)
  target_link_libraries(kcfg-session-test PRIVATE kcfg_plan_core)
  add_test(NAME kcfg-session COMMAND kcfg-session-test)
  add_executable(kcfg-native-review-test tests/native_review.cpp)
  target_include_directories(kcfg-native-review-test PRIVATE src)
  target_link_libraries(kcfg-native-review-test PRIVATE kcfg_plan_core)
  add_test(NAME kcfg-native-review COMMAND kcfg-native-review-test)
  add_executable(kcfg-review-test tests/review.cpp)
  target_include_directories(kcfg-review-test PRIVATE src)
  target_link_libraries(kcfg-review-test PRIVATE kcfg_plan_core kcfg_review)
  add_test(NAME kcfg-review-layout COMMAND kcfg-review-test)
  add_test(NAME kcfg-plan-contract COMMAND "${Python3_EXECUTABLE}" -I
    "${CMAKE_CURRENT_SOURCE_DIR}/tests/contract.py" "$<TARGET_FILE:kcfg-plan>")
  set(KCFG_NATIVE_CONF "" CACHE FILEPATH "Built Linux conf for the optional parser comparison test")
  if(KCFG_NATIVE_CONF)
    add_test(NAME kcfg-native-dependencies COMMAND "${Python3_EXECUTABLE}" -I
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/graph_export.py" "$<TARGET_FILE:kcfg-plan>" "${KCFG_NATIVE_CONF}")
  endif()
  find_program(TMUX_EXECUTABLE tmux)
  if(TMUX_EXECUTABLE)
    add_test(NAME kcfg-editor-terminal COMMAND "${Python3_EXECUTABLE}" -I
      "${CMAKE_CURRENT_SOURCE_DIR}/tests/contract.py" "$<TARGET_FILE:kcfg-plan>" --tmux
      Contract.test_editor_in_terminal Contract.test_mouse_in_terminal Contract.test_shortcut_hints_in_terminal
      Contract.test_native_review_in_terminal)
    if(KCFG_NATIVE_CONF)
      add_test(NAME kcfg-native-review-workflow COMMAND "${CMAKE_COMMAND}" -E env "KCFG_NATIVE_CONF=${KCFG_NATIVE_CONF}"
        "${Python3_EXECUTABLE}" -I "${CMAKE_CURRENT_SOURCE_DIR}/tests/contract.py" "$<TARGET_FILE:kcfg-plan>"
        --tmux Contract.test_native_review_workflow)
    endif()
  endif()
endif()
