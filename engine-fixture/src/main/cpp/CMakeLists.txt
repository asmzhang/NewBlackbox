cmake_minimum_required(VERSION 3.22)
project(EngineFixture LANGUAGES CXX)
add_library(engine_fixture SHARED fixture.cpp async_fixture.cpp)
target_link_options(engine_fixture PRIVATE -Wl,-z,max-page-size=16384)

