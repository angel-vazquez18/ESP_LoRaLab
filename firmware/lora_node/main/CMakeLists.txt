idf_component_register(
    SRCS
        "lora_node.c"
        "source/encoded_source.c"
        "source/esp32_source.c"
        "timing/clock_capture.c"
        "timing/clock_control.c"
        "timing/clock_commands.c"
        "radio/esp32_radio.c"
        "radio/node_radio.c"
        "radio/radio_config_json.c"
        "radio/rf_frames.c"
        "radio/rf_fragments.c"
        "radio/rf_reassembly.c"
        "radio/rf_ack.c"
        "radio/rf_sender.c"
        "radio/rf_execution.c"
        "radio/rf_echo.c"
        "radio/rf_faults.c"
        "radio/rf_fault_json.c"
        "security/frame_crypto.c"
        "security/session_crypto.c"
        "security/crypto_benchmark.c"
        "security/walkie_crypto.c"
        "radio/vendor/sx126x/sx126x.c"
        "audio/esp32_audio.c"
        "audio/pcm_samples.c"
        "audio/codec_clip.c"
        "platform/esp32_platform.c"
        "platform/esp32_ptt.c"
        "platform/esp32_display.c"
        "transport/serial_transport.c"
        "control/node_control.c"
        "memory/observations.c"
        "input/ptt_gate.c"
        "display/node_view.c"
        "walkie/walkie.c"
        "display/oled_panel.c"
        "artifacts/artifact_store.c"
        "protocol/strict_json.c"
        "protocol/clock_command_wire.c"
        "protocol/secure_json.c"
        "protocol/chunk_bytes.c"
    INCLUDE_DIRS "." "radio/vendor/sx126x"
    REQUIRES esp_driver_usb_serial_jtag esp_driver_uart esp_timer esp_system esp_hw_support
             esp_driver_i2s esp_driver_spi esp_driver_gpio esp_driver_i2c esp_driver_rmt
             nvs_flash espressif__cjson mbedtls heap esp_app_format loralab_codec2
)

# Fingerprint the wiring profile selected for this image.
if(CONFIG_LORALAB_BOARD_HOMAR_C5)
    set(BOARD_PROFILE_NAME "heltec_wifi_lora32_v43_homar_c5.json")
else()
    set(BOARD_PROFILE_NAME "heltec_wifi_lora32_v4.json")
endif()
set(BOARD_PROFILE_FILE "${CMAKE_CURRENT_LIST_DIR}/../../../hardware/boards/${BOARD_PROFILE_NAME}")

# Reconfigure when the profile changes.
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${BOARD_PROFILE_FILE}"
)

# Fingerprint the exact file bytes.
file(SHA256 "${BOARD_PROFILE_FILE}" BOARD_PROFILE_SHA256)

# Expose the hash as a C string.
target_compile_definitions(${COMPONENT_LIB} PRIVATE
    "BOARD_PROFILE_SHA256=\"${BOARD_PROFILE_SHA256}\""
)

if(CONFIG_LORALAB_VOICE03_CONSUMER)
    target_sources(${COMPONENT_LIB} PRIVATE "radio/voice_consumer_observation.c")
    target_compile_definitions(${COMPONENT_LIB} PRIVATE LORALAB_VOICE03_CONSUMER_ENABLED=1)
endif()

# Default builds omit the preset. A reviewed fixture can pass its separate
# JSON file using -DLORALAB_REVIEWED_CLOCK_PRESET=/absolute/path.
set(LORALAB_REVIEWED_CLOCK_PRESET "" CACHE FILEPATH "Reviewed board clock pin preset")
if(LORALAB_REVIEWED_CLOCK_PRESET)
    if(NOT CONFIG_IDF_TARGET_ESP32S3 OR NOT (CONFIG_LORALAB_RADIO_HELTEC_V42 OR CONFIG_LORALAB_RADIO_HELTEC_V43))
        message(FATAL_ERROR "A clock preset requires a supported ESP32-S3 radio board")
    endif()
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${LORALAB_REVIEWED_CLOCK_PRESET}")
    file(READ "${LORALAB_REVIEWED_CLOCK_PRESET}" preset)
    string(JSON fields LENGTH "${preset}")
    string(JSON revision GET "${preset}" profile_version)
    string(JSON board_hash GET "${preset}" board_manifest_sha256)
    string(JSON input_gpio GET "${preset}" input_gpio)
    string(JSON source_gpio GET "${preset}" source_gpio)
    string(JSON tolerance_us GET "${preset}" pulse_interval_tolerance_us)
    foreach(field profile_version input_gpio source_gpio pulse_interval_tolerance_us)
        string(JSON kind TYPE "${preset}" "${field}")
        if(NOT kind STREQUAL "NUMBER")
            message(FATAL_ERROR "Clock preset requires numeric ${field}")
        endif()
    endforeach()
    if(NOT fields EQUAL 5 OR NOT revision STREQUAL "1" OR NOT board_hash STREQUAL BOARD_PROFILE_SHA256 OR
       NOT input_gpio MATCHES "^(0|[1-9][0-9]?)$" OR NOT source_gpio MATCHES "^(0|[1-9][0-9]?)$" OR
       NOT tolerance_us MATCHES "^[1-9][0-9]*$" OR tolerance_us GREATER_EQUAL 50000 OR
       input_gpio GREATER 48 OR source_gpio GREATER 48 OR input_gpio EQUAL source_gpio)
        message(FATAL_ERROR "Clock preset does not match the selected board or timing constraints")
    endif()
    # Reserve every populated, strapping, flash and transport pin even if
    # an optional subsystem was built disabled.
    set(clock_reserved 0 2 3 4 5 6 7 8 9 10 11 12 13 14 17 18 19 20 21 22 23 24 25
                       26 27 28 29 30 31 32 33 34 35 36 37 38 39 40 43 44 45 46 47)
    if(CONFIG_LORALAB_BOARD_HOMAR_C5)
        list(APPEND clock_reserved 41 48)
    endif()
    if(input_gpio IN_LIST clock_reserved OR source_gpio IN_LIST clock_reserved)
        message(FATAL_ERROR "Clock preset collides with an existing board or carrier connection")
    endif()
    file(SHA256 "${LORALAB_REVIEWED_CLOCK_PRESET}" preset_sha256)
    target_sources(${COMPONENT_LIB} PRIVATE "platform/esp32_clock.c" "timing/clock_load.c")
    target_compile_definitions(${COMPONENT_LIB} PRIVATE
        LORALAB_CLOCK_LOAD_ENABLED=1
        LORALAB_CLOCK_INPUT_GPIO=${input_gpio}
        LORALAB_CLOCK_SOURCE_GPIO=${source_gpio}
        LORALAB_CLOCK_TOLERANCE_US=${tolerance_us}
        "LORALAB_CLOCK_PRESET_SHA256=\"${preset_sha256}\"")
endif()
