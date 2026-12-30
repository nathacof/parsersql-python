cmake_minimum_required(VERSION 3.26)
project(parsersql LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

option(PARSERSQL_SANITIZE "Build with the address and undefined-behavior sanitizers" OFF)

find_package(Python 3.11 REQUIRED COMPONENTS Interpreter Development.Module OPTIONAL_COMPONENTS Development.SABIModule)
find_package(nanobind CONFIG REQUIRED)

set(LIB ${CMAKE_CURRENT_SOURCE_DIR}/extern/ParserSQL)
if(NOT EXISTS ${LIB}/include/sql_parser/parser.h)
  message(FATAL_ERROR "ParserSQL is missing. Run: git submodule update --init")
endif()

# Node and statement names come from the library's own header.
set(NAMES ${CMAKE_CURRENT_BINARY_DIR}/names.inc)
add_custom_command(
  OUTPUT ${NAMES}
  COMMAND ${Python_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tools/gen_names.py ${LIB}/include/sql_parser/common.h ${NAMES}
  DEPENDS tools/gen_names.py ${LIB}/include/sql_parser/common.h)

nanobind_add_module(_core STABLE_ABI NB_STATIC
  src/_core.cpp ${NAMES}
  ${LIB}/src/sql_parser/arena.cpp
  ${LIB}/src/sql_parser/parser.cpp
  ${LIB}/src/sql_parser/mysql_statement_shape.cpp)
target_include_directories(_core PRIVATE ${LIB}/include ${CMAKE_CURRENT_BINARY_DIR})
if(PARSERSQL_SANITIZE)
  target_compile_options(_core PRIVATE -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer -g)
  target_link_options(_core PRIVATE -fsanitize=address,undefined)
endif()
install(TARGETS _core LIBRARY DESTINATION parsersql)
