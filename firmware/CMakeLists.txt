cmake_minimum_required(VERSION 3.16.0)

# The firmware version comes from version.txt, written by config_from_yaml.py from VERSION and git.
if(EXISTS "${CMAKE_CURRENT_LIST_DIR}/version.txt")
  file(STRINGS "${CMAKE_CURRENT_LIST_DIR}/version.txt" PROJECT_VER LIMIT_COUNT 1)
endif()
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${CMAKE_CURRENT_LIST_DIR}/version.txt")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(tylo-remote)
