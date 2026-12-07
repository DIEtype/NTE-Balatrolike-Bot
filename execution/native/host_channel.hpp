#pragma once
#include <windows.h>
#include <filesystem>
#include <stdexcept>
#include <string>

namespace training {
inline std::filesystem::path host_channel(const std::filesystem::path& hosts) {
    FILETIME created{}, exited{}, kernel{}, user{};
    if (!GetProcessTimes(GetCurrentProcess(), &created, &exited, &kernel, &user))
        throw std::runtime_error("cannot identify host process");
    ULARGE_INTEGER ticks{};
    ticks.HighPart = created.dwHighDateTime;
    ticks.LowPart = created.dwLowDateTime;
    return hosts / (std::to_wstring(GetCurrentProcessId()) + L"-" + std::to_wstring(ticks.QuadPart));
}
}
