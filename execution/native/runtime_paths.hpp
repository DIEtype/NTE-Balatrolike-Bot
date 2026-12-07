#pragma once
#include <windows.h>
#include <filesystem>
#include <stdexcept>

namespace training {
inline std::filesystem::path module_directory() {
    wchar_t path[32768]{};
    HMODULE module{};
    static int module_anchor{};
    const auto flags = GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT;
    if (!GetModuleHandleExW(flags, reinterpret_cast<LPCWSTR>(&module_anchor), &module))
        throw std::runtime_error("cannot locate plugin module");
    const auto size = GetModuleFileNameW(module, path, 32768);
    if (!size || size >= 32768) throw std::runtime_error("cannot locate plugin package");
    return std::filesystem::path(path).parent_path();
}

inline std::filesystem::path training_home() {
    wchar_t path[32768]{};
    const auto length = GetEnvironmentVariableW(L"BALATRO_TRAINING_HOME", path, 32768);
    if (length && length < 32768) return std::filesystem::path(path);

    // The DLL can be loaded from a generation cache under Anomaly/plugins.
    for (auto folder = module_directory(); folder.has_relative_path();
         folder = folder.parent_path()) {
        if (folder.filename() == L"plugins" && folder.parent_path().filename() == L"Anomaly")
            return folder.parent_path().parent_path() / L"Research" / L"NTE-Balatrolike-Bot";
    }
    throw std::runtime_error("set BALATRO_TRAINING_HOME when loading outside an Anomaly installation");
}
}
