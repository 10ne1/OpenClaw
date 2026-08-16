cmake_minimum_required(VERSION 3.2)

# Build options
option(Android "Android" OFF)

option(Emscripten "Build as WASM" OFF)
option(Extern_Config "Do not embed config file" ON)
set(EMSCRIPTEN_PATH "CHANGE ME PLEASE!!!/emsdk")

project(OpenClaw)

#if(NOT CMAKE_BUILD_TYPE)
#  set(CMAKE_BUILD_TYPE Release)
#endif()

set(CMAKE_CXX_STANDARD 11)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -O2 -g")

# CMake compiled directories with dependencies
add_subdirectory(Box2D)
add_subdirectory(libwap)
add_subdirectory(./ThirdParty/Tinyxml)
if (WIN32)
    add_subdirectory(MidiProc)
endif (WIN32)

#if(Android)
#    add_subdirectory(./ThirdParty/SDL2-2.0.5)
#    include_directories(./ThirdParty/SDL2-2.0.5/include/)
#    link_directories(./ThirdParty/SDL2-2.0.5/libs/armeabi/)
#    add_subdirectory(./ThirdParty/SDL2_gfx-1.0.1)
#endif(Android)

# Directories with headers
include_directories(./Box2D/)
include_directories(./libwap/)
include_directories(./ThirdParty/)
include_directories(./ThirdParty/Tinyxml/)
if (Emscripten)
    include_directories("${EMSCRIPTEN_PATH}/upstream/emscripten/system/include/emscripten/")
endif (Emscripten)

# Directories with libs
link_directories(./libwap)
link_directories(./Box2D)
if (WIN32)
    link_directories(./ThirdParty/SDL2/lib/x86)
    link_directories(./Build_Release)
endif (WIN32)

set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ../Build_Release)
set(CMAKE_LIBRARY_OUTPUT_DIRECTORY ../android/libs/armeabi-v7a)

# Cmake target definitions
if(Android)
    set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -DANDROID")
    add_library(openclaw SHARED "")
else (Android)
    add_executable(openclaw "")
endif(Android)

add_subdirectory(OpenClaw)

# ASSETS.ZIP is built from Build_Release/ASSETS, not committed
#
# The archive is a pure derived artifact -- a zip of Build_Release/ASSETS,
# which is itself tracked -- so committing it stored the same content twice.
# It was also tracked while listed in .gitignore, which does nothing for a file
# already in the index, and being a compressed blob it could not be delta'd:
# 116 revisions of it cost 26.1 MB of history for content the repository
# already had. Worse, regenerating it changed every byte while changing no
# content, because each of the 216 entries carries its own timestamp.
#
# Nothing used to build it. CMake only ever referenced it, and then only for
# the Emscripten target's --preload-file; the sole thing that created it was
# build_and_run.sh, which does not work (it calls bare `cmake ..` without
# -DCMAKE_POLICY_VERSION_MINIMUM=3.5). So it had to be committed for a clone to
# run at all. This target is what makes untracking it safe.
#
# -X drops uid/gid and extra timestamp fields and -FS syncs against the
# directory rather than rewriting from scratch, so an unchanged ASSETS gives a
# byte-identical archive instead of a fresh 477 KB of churn.
set(ASSETS_DIR "${CMAKE_CURRENT_SOURCE_DIR}/Build_Release/ASSETS")
set(ASSETS_ZIP "${CMAKE_CURRENT_SOURCE_DIR}/Build_Release/ASSETS.ZIP")

find_program(ZIP_EXECUTABLE zip)
if (NOT ZIP_EXECUTABLE)
    if (EXISTS "${ASSETS_ZIP}")
        message(WARNING
            "`zip` not found, so ASSETS.ZIP cannot be rebuilt. An existing one is "
            "present and will be used as it is -- but it will NOT pick up any "
            "change made under Build_Release/ASSETS.")
    else()
        message(FATAL_ERROR
            "`zip` not found and Build_Release/ASSETS.ZIP does not exist. The game "
            "loads it at runtime (config.xml <CustomArchive>), so it must be built. "
            "Install zip (Gentoo: app-arch/zip) and re-run cmake.")
    endif()
else()
    # CONFIGURE_DEPENDS re-globs at build time, so a newly added asset is picked
    # up without re-running cmake. It needs 3.12; this project declares 3.2, so
    # fall back to a configure-time glob on older CMake.
    if (CMAKE_VERSION VERSION_GREATER_EQUAL 3.12)
        file(GLOB_RECURSE ASSETS_FILES CONFIGURE_DEPENDS "${ASSETS_DIR}/*")
    else()
        file(GLOB_RECURSE ASSETS_FILES "${ASSETS_DIR}/*")
    endif()

    add_custom_command(
        OUTPUT "${ASSETS_ZIP}"
        COMMAND "${ZIP_EXECUTABLE}" -q -r -X -FS "${ASSETS_ZIP}" .
        WORKING_DIRECTORY "${ASSETS_DIR}"
        DEPENDS ${ASSETS_FILES}
        COMMENT "Packing Build_Release/ASSETS -> ASSETS.ZIP"
        VERBATIM)

    add_custom_target(assets_zip DEPENDS "${ASSETS_ZIP}")
    # The Emscripten link line preloads the archive, so it has to exist before
    # openclaw is linked, not merely before it is run.
    add_dependencies(openclaw assets_zip)
endif()

# Linker settings
list(APPEND TARGET_LIBS
    libwap
    tinyxml
    Box2D
)
if (Emscripten)
    if (Extern_Config)
        set(CONFIG_PRELOAD_FILE "")
    else (Extern_Config)
        set(CONFIG_PRELOAD_FILE "--preload-file ../Build_Release/config.xml@config.xml")
    endif (Extern_Config)
    set_target_properties(openclaw PROPERTIES LINK_FLAGS "-s FETCH -s WASM=1 -s BINARYEN_METHOD='native-wasm' -s EXPORTED_FUNCTIONS='[_main]' -s USE_SDL=2 -s USE_SDL_IMAGE=2 -s SDL2_IMAGE_FORMATS='[\"pcx\",\"png\",\"tga\"]' -s USE_SDL_TTF=2 -s USE_SDL_GFX=2 -s ASYNCIFY=1 -s TOTAL_MEMORY=268435456 ${CONFIG_PRELOAD_FILE} --preload-file ../Build_Release/CLAW.REZ@CLAW.REZ --preload-file ../Build_Release/ASSETS.ZIP@ASSETS.ZIP --preload-file ../Build_Release/console02.tga@console02.tga --preload-file ../Build_Release/clacon.ttf@clacon.ttf")
else (Emscripten)
    list(APPEND TARGET_LIBS
            SDL2
            SDL2_mixer
            SDL2_ttf
            SDL2_image
            SDL2_gfx
            )
    if (WIN32)
        list(APPEND TARGET_LIBS
                Rpcrt4
                )
    else (WIN32)
        # TODO: Is it really important???
        list(APPEND TARGET_LIBS
                stdc++
                m
                )
    endif (WIN32)
    if (Android)
        list(APPEND TARGET_LIBS
                GLESv2
                GLESv1_CM
                dl
                log
                android
                )
    endif (Android)
endif (Emscripten)

target_link_libraries(openclaw ${TARGET_LIBS})
