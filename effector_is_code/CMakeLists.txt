cmake_minimum_required(VERSION 3.22)
project(EffectorIsCode VERSION 0.1.0 LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(MSVC)
    add_compile_options(/utf-8 /bigobj)
    add_compile_definitions(_CRT_SECURE_NO_WARNINGS NOMINMAX WIN32_LEAN_AND_MEAN)
    # JUCE 8.0.6's WebView2 finder requires a nonempty target processor.
    if(NOT CMAKE_SYSTEM_PROCESSOR AND CMAKE_CXX_COMPILER_ARCHITECTURE_ID)
        string(TOLOWER "${CMAKE_CXX_COMPILER_ARCHITECTURE_ID}" CMAKE_SYSTEM_PROCESSOR)
    endif()
endif()

set(EIC_THIRD_PARTY "${CMAKE_CURRENT_SOURCE_DIR}/third_party")
set(JUCE_WEBVIEW2_PACKAGE_LOCATION "${EIC_THIRD_PARTY}/webview2" CACHE PATH "WebView2 NuGet root" FORCE)

if(NOT EXISTS "${EIC_THIRD_PARTY}/JUCE/CMakeLists.txt")
    message(FATAL_ERROR "JUCE not found at ${EIC_THIRD_PARTY}/JUCE. Run scripts/Fetch-EffectorDeps.ps1 first.")
endif()

add_subdirectory("${EIC_THIRD_PARTY}/JUCE" JUCE EXCLUDE_FROM_ALL)

# 1. Core library (Cmajor JIT engine + SafetyGuard + Localhost IPC)
add_library(EffectorCore STATIC
    src/dsp/SafetyGuard.cpp
    src/dsp/CmajorEngine.cpp
    src/ipc/InstanceServer.cpp
)

target_include_directories(EffectorCore PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/src"
    "${EIC_THIRD_PARTY}/cmajor/include"
    "${EIC_THIRD_PARTY}/httplib"
    "${EIC_THIRD_PARTY}"
)

target_compile_definitions(EffectorCore PUBLIC
    CMAJOR_DLL=1
)

if(WIN32)
    target_link_libraries(EffectorCore PUBLIC ws2_32)
endif()

# 2. Embedded React/Canvas Autochroma UI assets
set(EIC_UI_DIST "${CMAKE_CURRENT_SOURCE_DIR}/ui/dist")
if(NOT EXISTS "${EIC_UI_DIST}/index.html")
    message(FATAL_ERROR "UI dist not found at ${EIC_UI_DIST}. Run npm run build in effector_is_code/ui first.")
endif()

juce_add_binary_data(EffectorIsCodeUI
    HEADER_NAME "EffectorIsCodeUIData.h"
    NAMESPACE EffectorIsCodeUIData
    SOURCES
        "${EIC_UI_DIST}/index.html"
        "${EIC_UI_DIST}/assets/app.js"
        "${EIC_UI_DIST}/assets/index.css"
)

# 3. JUCE 8 VST3 Plugin target
juce_add_plugin(EffectorIsCode
    COMPANY_NAME "EffectorIsCode"
    PRODUCT_NAME "EffectorIsCode"
    PLUGIN_MANUFACTURER_CODE EicA
    PLUGIN_CODE Eic1
    FORMATS VST3
    IS_SYNTH FALSE
    NEEDS_MIDI_INPUT FALSE
    NEEDS_MIDI_OUTPUT FALSE
    IS_MIDI_EFFECT FALSE
    EDITOR_WANTS_KEYBOARD_FOCUS TRUE
    COPY_PLUGIN_AFTER_BUILD FALSE
    NEEDS_WEBVIEW2 TRUE
    VST3_CATEGORIES Fx Tools
)

target_sources(EffectorIsCode PRIVATE
    src/PluginProcessor.cpp
    src/PluginEditor.cpp
)

target_compile_definitions(EffectorIsCode PUBLIC
    JUCE_WEB_BROWSER=1
    JUCE_USE_WIN_WEBVIEW2=1
    JUCE_USE_WIN_WEBVIEW2_WITH_STATIC_LINKING=1
    JUCE_VST3_CAN_REPLACE_VST2=0
    JUCE_DISPLAY_SPLASH_SCREEN=0
    JUCE_REPORT_APP_USAGE=0
    JUCE_USE_CURL=0
)

target_link_libraries(EffectorIsCode PRIVATE
    EffectorCore
    EffectorIsCodeUI
    juce::juce_audio_utils
    juce::juce_gui_extra
    juce::juce_recommended_config_flags
    juce::juce_recommended_lto_flags
)

set(EIC_CMAJOR_DLL "${EIC_THIRD_PARTY}/cmajor_bin/CmajPerformer.dll")
if(WIN32 AND NOT EXISTS "${EIC_CMAJOR_DLL}")
    message(FATAL_ERROR "CmajPerformer.dll not found at ${EIC_CMAJOR_DLL}. Run scripts/Fetch-EffectorDeps.ps1 first.")
endif()
if(EXISTS "${EIC_CMAJOR_DLL}")
    add_custom_command(TARGET EffectorIsCode_VST3 POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            "${EIC_CMAJOR_DLL}"
            "$<TARGET_FILE_DIR:EffectorIsCode_VST3>/CmajPerformer.dll"
        COMMENT "Bundling CmajPerformer.dll inside EffectorIsCode.vst3"
    )
endif()

# 4. Standalone C++ Core Unit Tests
enable_testing()
add_executable(effector_tests
    tests/CoreTests.cpp
)
target_link_libraries(effector_tests PRIVATE EffectorCore)

if(EXISTS "${EIC_CMAJOR_DLL}")
    add_custom_command(TARGET effector_tests POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            "${EIC_CMAJOR_DLL}"
            "$<TARGET_FILE_DIR:effector_tests>/CmajPerformer.dll"
        COMMENT "Copying CmajPerformer.dll next to effector_tests"
    )
endif()

add_test(NAME EffectorCoreTests COMMAND effector_tests)
set_tests_properties(EffectorCoreTests PROPERTIES
    ENVIRONMENT "EFFECTOR_DISCOVERY_DIR=${CMAKE_CURRENT_BINARY_DIR}/test-discovery")

if(WIN32)
    add_executable(effector_editor_tests tests/EditorTests.cpp)
    target_include_directories(effector_editor_tests PRIVATE "${EIC_THIRD_PARTY}/JUCE/modules")
    target_compile_definitions(effector_editor_tests PRIVATE JUCE_GLOBAL_MODULE_SETTINGS_INCLUDED=1)
    target_link_libraries(effector_editor_tests PRIVATE EffectorIsCode EffectorCore)
    add_test(NAME EffectorEditorTests COMMAND effector_editor_tests)
    set_tests_properties(EffectorEditorTests PROPERTIES
        ENVIRONMENT "EFFECTOR_DISCOVERY_DIR=${CMAKE_CURRENT_BINARY_DIR}/test-discovery")
endif()
