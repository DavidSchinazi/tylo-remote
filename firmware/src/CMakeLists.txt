FILE(GLOB_RECURSE app_sources ${CMAKE_SOURCE_DIR}/src/*.cpp ${CMAKE_SOURCE_DIR}/lib/tylo_proto/*.cpp)

idf_component_register(
  SRCS ${app_sources}
  INCLUDE_DIRS "." "${CMAKE_SOURCE_DIR}/lib/tylo_proto"
  REQUIRES esp_wifi esp_netif esp_event nvs_flash esp_http_client esp_https_ota app_update esp_partition
           mbedtls json driver esp_timer lwip
)
