#pragma once
#include <anomaly/sdk/cpp.hpp>
#include <anomaly/sdk/services/ipc.h>
#include <array>
#include <cstdint>

namespace city_traffic {
inline constexpr char endpoint[] = "b1ank.city-paver.traffic";
inline constexpr AnomalyIpcSchemaHashV1 request_hash{"city-paver-target-traffic-v1"};
inline constexpr AnomalyIpcSchemaHashV1 response_hash{"city-paver-traffic-result-v1"};

struct Request {
    std::int64_t revision;
    std::array<std::uint32_t, 4> card, building;
};
static_assert(sizeof(Request) == 40);
enum class Result : std::uint8_t { unavailable, stale, duplicate, rejected, submitted };

inline AnomalyIpcEndpointSelectorV1 selector() {
    AnomalyIpcEndpointSelectorV1 s{sizeof(s)};
    s.endpoint_id = anomaly::sdk::StringView(endpoint);
    s.major_version = 1;
    s.request_schema = request_hash;
    s.response_schema = response_hash;
    return s;
}
}
