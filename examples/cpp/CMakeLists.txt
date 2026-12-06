# The C++ example of cpp.yml: a library, a program, CTest tests labelled by level and gcov
# coverage (EXAMPLE_COVERAGE=ON), read by gcovr in run-level.sh.
cmake_minimum_required(VERSION 3.25)
project(ci_example_cpp LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
option(EXAMPLE_COVERAGE "Build with gcov coverage" OFF)
add_compile_options(-Wall -Wextra -Werror)
if(EXAMPLE_COVERAGE)
  add_compile_options(--coverage -O0)
  add_link_options(--coverage)
endif()

add_library(text STATIC src/text.cpp)
target_include_directories(text PUBLIC src)
add_executable(shout src/main.cpp)
target_link_libraries(shout PRIVATE text)

enable_testing()
add_executable(test_initials tests/unit/test_initials.cpp)
target_link_libraries(test_initials PRIVATE text)
add_test(NAME initials COMMAND test_initials)
set_tests_properties(initials PROPERTIES LABELS unit)
# The program itself, as a user runs it.
add_test(NAME shout COMMAND shout "  hello ")
set_tests_properties(shout PROPERTIES LABELS integration PASS_REGULAR_EXPRESSION "^HELLO!\n$")
add_test(NAME shout-usage COMMAND shout)
set_tests_properties(shout-usage PROPERTIES LABELS integration PASS_REGULAR_EXPRESSION "^usage: shout TEXT\n$")
