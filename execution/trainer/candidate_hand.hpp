#pragma once
#include <anomaly/sdk/cpp.hpp>
#include <windows.h>
#include <algorithm>
#include <climits>
#include <functional>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

struct CandidateCard {
    std::string instance_id;
    std::string card_id;
    bool selected;
    int64_t shop_final_price;
    std::vector<std::string> attach_effects;
};

enum class HandReadState { not_called, call_failed, empty, parse_failed, success };
inline const char* hand_state_name(HandReadState state) {
    switch (state) {
    case HandReadState::not_called: return "not_called";
    case HandReadState::call_failed: return "call_failed";
    case HandReadState::empty: return "empty";
    case HandReadState::parse_failed: return "parse_failed";
    case HandReadState::success: return "success";
    }
    return "unknown";
}
struct CandidateHand {
    uint32_t index{}, serial{};
    bool game_thread{}, candidate_matched{}, getter_resolved{};
    HandReadState state{HandReadState::not_called};
    std::vector<CandidateCard> cards;
    bool from_property{}, property_read{};
    // Read through the reflection collector: the component's own HandCards
    // storage was copied by another in-process plugin, so this receipt carries
    // the artifact file name and no rows of its own.
    bool from_reflection{};
    std::string artifact;
    std::optional<uint64_t> game_tick;
};

inline bool valid_hand_identifier(const std::string& id) {
    return !id.empty() && id.size() <= INT_MAX &&
           std::all_of(id.begin(), id.end(), [](unsigned char c) { return c >= 32; }) &&
           MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, id.data(), static_cast<int>(id.size()), nullptr, 0)>0;
}

// The typed declaration determines ownership. Binding a value return extends
// its lifetime through the loop; a reference return remains borrowed. No
// element, view, or allocator-owned buffer escapes the callback.
template<class Component, class Project>
const char* copy_candidate_hand(AnomalyGenerationHandleV1 expected, AnomalyGenerationHandleV1 supplied,
                                Component* component, Project project, CandidateHand& observation) {
    if (!component || !expected.id || expected.id != supplied.id || expected.generation != supplied.generation)
        return "typed_candidate_mismatch";
    observation.state = HandReadState::call_failed;
    try {
        const auto& cards = component->GetHandCards();
        observation.state = HandReadState::parse_failed;
        std::set<std::string> seen;
        std::vector<CandidateCard> result;
        for (const auto& card : cards) {
            CandidateCard row = project(card);
            if (!valid_hand_identifier(row.instance_id) || !valid_hand_identifier(row.card_id) ||
                !seen.insert(row.instance_id).second) return "invalid_card_ids";
            if (!std::all_of(row.attach_effects.begin(), row.attach_effects.end(), valid_hand_identifier))
                return "invalid_card_attributes";
            result.push_back(std::move(row));
        }
        observation.cards = std::move(result);
        observation.state = observation.cards.empty() ? HandReadState::empty : HandReadState::success;
        return observation.cards.empty() ? "empty_hand" : "ok";
    } catch (...) {
        return observation.state == HandReadState::call_failed ? "getter_call_failed" : "hand_parse_failed";
    }
}

using CandidateHandReader = std::function<const char*(AnomalyGenerationHandleV1, CandidateHand&)>;

inline const char* inspect_candidate_hand(const AnomalyHostApiV1* host, CandidateHand& observation,
                                          const CandidateHandReader& reader) {
    anomaly::sdk::Host services(host);
    const auto* framework = services.Query<AnomalyUe5FrameworkServiceV1>(ANOMALY_UE5_FRAMEWORK_SERVICE_V1_ID).get();
    if (!framework || framework->struct_size < sizeof(*framework) || !framework->is_game_thread)
        return "game_thread_check_unavailable";
    if (!framework->is_game_thread(framework->user)) return "outside_game_thread";
    observation.game_thread = true;
    if (observation.from_property && framework->tick_sequence)
        observation.game_tick = framework->tick_sequence(framework->user);
    const auto* objects = services.Query<AnomalyUe5ObjectsServiceV1>(ANOMALY_UE5_OBJECTS_SERVICE_V1_ID).get();
    if (!objects || objects->struct_size < offsetof(AnomalyUe5ObjectsServiceV1, snapshot_at) + sizeof(objects->snapshot_at)
        || !objects->snapshot_at) return "object_catalog_unavailable";
    AnomalyUe5ObjectSnapshotV1 entry{sizeof(entry)};
    if (objects->snapshot_at(objects->user, observation.index, &entry).code || !entry.handle.id ||
        ANOMALY_UE5_OBJECT_HANDLE_INDEX(entry.handle) != observation.index ||
        ANOMALY_UE5_OBJECT_HANDLE_SERIAL(entry.handle) != observation.serial)
        return "candidate_changed";
    observation.candidate_matched = true;
    if (!observation.from_property && objects->struct_size >= sizeof(*objects) && objects->find_exact) {
        AnomalyGenerationHandleV1 getter{};
        const auto path = anomaly::sdk::StringView("/Script/HTGame.HTBalatroLikeComponent.GetHandCards");
        observation.getter_resolved = !objects->find_exact(objects->user, path, &getter).code && getter.id;
    }
    if (!reader) return "typed_hand_reader_unavailable";
    try {
        return reader(entry.handle, observation);
    } catch (...) {
        observation.cards.clear();
        if (observation.state == HandReadState::not_called) return "reader_setup_failed";
        if (observation.state == HandReadState::call_failed) return "getter_call_failed";
        observation.state = HandReadState::parse_failed;
        return "hand_parse_failed";
    }
}
