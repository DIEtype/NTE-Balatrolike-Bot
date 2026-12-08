#pragma once
#include <anomaly/sdk/services/core.h>
#include <windows.h>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <string_view>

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

inline std::filesystem::path environment_directory(const wchar_t* name) {
    wchar_t path[32768]{};
    const auto length = GetEnvironmentVariableW(name, path, 32768);
    if (!length || length >= 32768) return {};
    std::filesystem::path directory(path);
    return directory.is_absolute() ? directory : std::filesystem::path{};
}

inline std::filesystem::path package_directory(const AnomalyCoreServiceV1* core) {
    if (!core || core->struct_size < offsetof(AnomalyCoreServiceV1, plugin_directory) + sizeof(core->plugin_directory)
        || !core->plugin_directory) return {};
    size_t size{};
    const auto measured = core->plugin_directory(core->user, nullptr, &size);
    if ((measured.code != ANOMALY_STATUS_V1_OK && measured.code != ANOMALY_STATUS_V1_BUFFER_TOO_SMALL)
        || size < 2 || size > 131072) return {};
    std::string utf8(size, '\0');
    const auto status = core->plugin_directory(core->user, utf8.data(), &size);
    if (status.code != ANOMALY_STATUS_V1_OK || size < 2 || size > utf8.size() || utf8[size - 1] != '\0') return {};
    const auto directory = std::filesystem::u8path(utf8.data(), utf8.data() + size - 1);
    return directory.is_absolute() ? directory : std::filesystem::path{};
}

inline bool directory_name_is(const std::filesystem::path& folder, std::wstring_view name) {
    const auto value = folder.filename().native();
    return CompareStringOrdinal(value.data(), static_cast<int>(value.size()),
                                name.data(), static_cast<int>(name.size()), TRUE) == CSTR_EQUAL;
}

inline std::filesystem::path installation_root(const std::filesystem::path& package) {
    for (auto folder = package; folder.has_relative_path(); folder = folder.parent_path()) {
        if (!directory_name_is(folder, L"plugins")) continue;
        const auto runtime = folder.parent_path();
        std::error_code error;
        if (directory_name_is(runtime, L"Anomaly") || std::filesystem::is_regular_file(runtime / L"Anomaly.Core.dll", error))
            return runtime.parent_path();
    }
    return {};
}

inline std::filesystem::path anomaly_root(const std::filesystem::path& package,
                                          const std::filesystem::path& module) {
    if (auto root = installation_root(package); !root.empty()) return root;
    if (auto root = installation_root(module); !root.empty()) return root;
    return environment_directory(L"ANOMALY_ROOT");
}

inline bool writable_sessions(const std::filesystem::path& home) {
    const auto hosts = home / L"sessions/hosts";
    std::error_code error;
    std::filesystem::create_directories(hosts, error);
    if (error) return false;
    const auto access = CreateFileW(hosts.c_str(), FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS, nullptr);
    if (access == INVALID_HANDLE_VALUE) return false;
    CloseHandle(access);
    return true;
}

inline std::filesystem::path training_home(const std::filesystem::path& root) {
    if (auto explicit_home = environment_directory(L"BALATRO_TRAINING_HOME"); !explicit_home.empty()) {
        if (writable_sessions(explicit_home)) return explicit_home;
        throw std::runtime_error("BALATRO_TRAINING_HOME is not writable");
    }
    if (!root.empty()) {
        const auto installed = root / L"Research/NTE-Balatrolike-Bot";
        if (writable_sessions(installed)) return installed;
    }
    if (const auto local = environment_directory(L"LOCALAPPDATA"); !local.empty()) {
        const auto per_user = local / L"NTE-Balatrolike-Bot";
        if (writable_sessions(per_user)) return per_user;
    }
    throw std::runtime_error("cannot open a writable trainer data directory");
}

inline void log_startup_error(const AnomalyCoreServiceV1* core, const char* message) {
    OutputDebugStringA(message);
    if (core && core->log) {
        const std::string_view text(message);
        core->log(core->user, ANOMALY_CORE_LOG_LEVEL_V1_ERROR, {text.data(), text.size()});
    }
}
}
