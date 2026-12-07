cmake_minimum_required(VERSION 3.20)
project(road_topology CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

find_package(Threads REQUIRED)
find_package(OpenMP REQUIRED)
find_package(ZLIB REQUIRED)
find_package(Arrow REQUIRED)
find_package(Parquet REQUIRED)
find_package(PROJ REQUIRED CONFIG)
find_path(OSMIUM_INCLUDE_DIR osmium/version.hpp REQUIRED)
find_path(PROTOZERO_INCLUDE_DIR protozero/version.hpp REQUIRED)

add_executable(road_topology road_topology.cpp)
target_include_directories(road_topology PRIVATE ${OSMIUM_INCLUDE_DIR} ${PROTOZERO_INCLUDE_DIR})
target_link_libraries(road_topology PRIVATE
  Arrow::arrow_shared Parquet::parquet_shared PROJ::proj
  ZLIB::ZLIB Threads::Threads OpenMP::OpenMP_CXX)
