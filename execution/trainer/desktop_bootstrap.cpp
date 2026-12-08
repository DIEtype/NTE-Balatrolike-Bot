#include "../native/runtime_paths.hpp"

#include <iostream>
#include <string>
#include <string_view>

namespace fs = std::filesystem;

namespace {
std::wstring quote(const fs::path& path) { return L"\"" + path.wstring() + L"\""; }

void run(const fs::path& exe, const std::wstring& arguments, const fs::path& cwd, bool wait) {
    auto command = quote(exe) + arguments;
    STARTUPINFOW startup{sizeof(startup)};
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(exe.c_str(), command.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW,
                        nullptr, cwd.c_str(), &startup, &process)) {
        throw std::runtime_error("cannot start process: " + std::to_string(GetLastError()));
    }
    CloseHandle(process.hThread);
    if (wait) {
        DWORD code{};
        const bool ok = WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0 &&
                        GetExitCodeProcess(process.hProcess, &code) && code == 0;
        CloseHandle(process.hProcess);
        if (!ok) throw std::runtime_error("cannot unpack desktop runtime");
    } else {
        CloseHandle(process.hProcess);
    }
}

bool complete(const fs::path& desktop) {
    return fs::is_regular_file(desktop / L"python/pythonw.exe") &&
           fs::is_regular_file(desktop / L"app/execution/trainer/trainer_gui.py");
}

fs::path prepare(const fs::path& home, std::wstring_view version) {
    const auto versions = home / L"bundled";
    const auto desktop = versions / version;
    if (complete(desktop)) return desktop;
    fs::create_directories(versions);
    const auto stage = versions / (L"stage-" + std::to_wstring(GetCurrentProcessId()) + L"-" +
                                   std::to_wstring(GetTickCount64()));
    if (!fs::create_directory(stage)) throw std::runtime_error("cannot create a new staging directory");
    struct Cleanup {
        const fs::path& path;
        ~Cleanup() { std::error_code error; fs::remove_all(path, error); }
    } cleanup{stage};

    wchar_t system[MAX_PATH]{};
    const auto length = GetSystemDirectoryW(system, MAX_PATH);
    if (!length || length >= MAX_PATH) throw std::runtime_error("cannot locate the Windows system directory");
    const auto archive = training::module_directory() / L"desktop.zip";
    // Unpack outside the game's process. A completed version survives plugin reloads.
    run(fs::path(system) / L"tar.exe", L" -xf " + quote(archive) + L" -C " + quote(stage), home, true);
    if (!complete(stage)) throw std::runtime_error("desktop runtime is incomplete");
    std::error_code error;
    fs::rename(stage, desktop, error);
    if (error && !complete(desktop)) throw fs::filesystem_error("publish desktop runtime", stage, desktop, error);
    return desktop;
}
}

int wmain(int argc, wchar_t** argv) {
    try {
        if (argc != 4 && argc != 5) return 2;
        const fs::path home = argv[1];
        const fs::path root = argc == 5 ? fs::path(argv[4]) : fs::path{};
        const std::wstring_view version = argv[2], host = argv[3];
        if (!home.is_absolute() || (!root.empty() && !root.is_absolute()) || version.empty() || version[0] == L'.' ||
            version.find_first_not_of(L"0123456789.") != version.npos || host.empty() ||
            host.find_first_not_of(L"0123456789-") != host.npos) return 2;
        const auto desktop = prepare(home, version);
        if (!SetEnvironmentVariableW(L"BALATRO_TRAINING_HOME", home.c_str()))
            throw std::runtime_error("cannot set trainer data directory");
        if (!root.empty() && !SetEnvironmentVariableW(L"ANOMALY_ROOT", root.c_str()))
            throw std::runtime_error("cannot set Anomaly root");
        const auto script = desktop / L"app/execution/trainer/trainer_gui.py";
        run(desktop / L"python/pythonw.exe", L" -B -E -X utf8 " + quote(script) +
            L" --execution-only --host " + std::wstring(host), home, false);
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        OutputDebugStringA(error.what());
        MessageBoxW(nullptr, L"无法准备或启动桌面训练器。请从 Anomaly 重新安装黑羽策略训练。",
                    L"黑羽策略助手", MB_ICONERROR | MB_OK);
        return 1;
    }
}
