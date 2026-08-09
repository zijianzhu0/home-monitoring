cmake_minimum_required(VERSION 3.16)
project(mqtt_starter LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(PahoMqttCpp REQUIRED)

add_executable(publisher publisher.cpp)
target_link_libraries(publisher PRIVATE PahoMqttCpp::paho-mqttpp3)

add_executable(subscriber subscriber.cpp)
target_link_libraries(subscriber PRIVATE PahoMqttCpp::paho-mqttpp3)
