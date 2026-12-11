// Balatro hand collector for Anomaly.
//
// Reads HTBalatroLikeComponent.HandCards from the live game process without
// calling GetHandCards: GObjects is located through the host's signature
// service, the component is reached by object index and serial, and the field
// offsets are read out of the engine's own reflection metadata at run time.
//
// The collector owns a request/reply directory next to the trainer's session
// directory. A caller writes "<ticket> <index> <serial>" to hand/request.txt;
// the collector publishes hand/<ticket>.json (the evidence artifact) and
// hand/<ticket>.status (one ASCII token the caller can act on without a JSON
// parser).
#include <anomaly/sdk/cpp.hpp>
#include <anomaly/sdk/services/core.h>
#include <anomaly/sdk/services/interop.h>
#include <anomaly/sdk/services/ue5.h>
#include <windows.h>
#include "ue5_hand.hpp"
#include "../vendor/city-paver/traffic_service.hpp"
#include "../native/runtime_paths.hpp"
#include <map>
#include <mutex>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <optional>
#include <sstream>
#include <string>
#include <vector>

namespace fs = std::filesystem;
using namespace std::chrono_literals;
using anomaly::sdk::StringView;

namespace {

// The same GObjects instruction the host profile records for this build.
constexpr char kObjectsPattern[] =
    "48 8B 05 ?? ?? ?? ?? 48 8B 0C C8 48 8B 04 D1 C3 33 C0 48 8B 00 C3";
constexpr char kModuleName[] = "HTGame.exe";
constexpr char kSectionName[] = ".text";
constexpr std::uint32_t kMaximumSnapshotArrayCount = 4096;

long long utc_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}

std::string json_quoted(std::string_view value) {
    std::string text = "\"";
    for (unsigned char character : value) {
        if (character == '"' || character == '\\') text += '\\';
        if (character >= 32) text += static_cast<char>(character);
    }
    return text + '"';
}

std::string hex(std::uintptr_t value) {
    char buffer[32]{};
    std::snprintf(buffer, sizeof(buffer), "0x%llx", static_cast<unsigned long long>(value));
    return buffer;
}

// Mirrors the trainer's host_channel: process id plus creation time.
fs::path host_directory(const fs::path& home) {
    FILETIME created{}, exited{}, kernel{}, user{};
    if (!GetProcessTimes(GetCurrentProcess(), &created, &exited, &kernel, &user)) return {};
    ULARGE_INTEGER ticks{};
    ticks.HighPart = created.dwHighDateTime;
    ticks.LowPart = created.dwLowDateTime;
    return home / L"sessions" / L"hosts" /
        (std::to_wstring(GetCurrentProcessId()) + L"-" + std::to_wstring(ticks.QuadPart));
}

bool publish(const fs::path& path, std::string_view content) {
    auto temporary = path;
    temporary += L".tmp";
    std::ofstream out(temporary, std::ios::binary | std::ios::trunc);
    out.write(content.data(), static_cast<std::streamsize>(content.size()));
    out.close();
    if (!out) return false;
    return MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING) != 0;
}

bool json_balanced(std::string_view text) {
    int depth = 0;
    bool in_string = false;
    bool escaped = false;
    for (const char character : text) {
        if (in_string) {
            if (escaped) escaped = false;
            else if (character == '\\') escaped = true;
            else if (character == '"') in_string = false;
            continue;
        }
        if (character == '"') in_string = true;
        else if (character == '{' || character == '[') ++depth;
        else if (character == '}' || character == ']') { if (--depth < 0) return false; }
    }
    return depth == 0 && !in_string;
}

struct Collector {
    const AnomalyIpcServiceV1* ipc{};
    std::mutex traffic_mutex;
    std::map<std::pair<uint64_t,uint64_t>,std::string> traffic_results;
    AnomalyGenerationHandleV1 traffic_call{};
    static void ANOMALY_CALL traffic_complete(void* raw, AnomalyGenerationHandleV1 handle,
                                               AnomalyStatusV1 status,AnomalyByteSpanV1 data) noexcept {
        try {
            auto& self=*static_cast<Collector*>(raw);
            std::string result="traffic_delivery_uncertain";
            if(!status.code && data.data && data.size==sizeof(city_traffic::Result)) {
                city_traffic::Result reply{};
                std::memcpy(&reply,data.data,sizeof(reply));
                switch(reply) {
                    case city_traffic::Result::submitted: result="submitted";break;
                    case city_traffic::Result::stale: result="revision_mismatch";break;
                    case city_traffic::Result::duplicate: result="traffic_already_attempted";break;
                    case city_traffic::Result::unavailable: result="traffic_unavailable";break;
                    case city_traffic::Result::rejected: result="traffic_rejected";break;
                }
            }
            std::lock_guard lock(self.traffic_mutex);
            self.traffic_results[{handle.id,handle.generation}]=std::move(result);
        }catch(...){}
    }
    const AnomalyHostApiV1* host{};
    const AnomalyCoreServiceV1* core{};
    const AnomalySignatureServiceV1* signature{};
    const AnomalyUe5NamesServiceV1* names{};
    const AnomalyUe5ObjectsServiceV1* objects{};
    const AnomalyUe5FrameworkServiceV1* framework{};
    const AnomalyUe5ProcessEventServiceV1* events{};
    const AnomalyNteUiButtonsServiceV1* ui{};
    fs::path home;
    fs::path session;    // <home>/sessions/hosts/<pid>-<created>
    fs::path directory;  // session/hand, the rendezvous directory
    std::uintptr_t instruction{};
    hand_collector::Registry registry{};
    bool registry_ready{};
    std::string registry_reason{"registry_not_opened"};
    std::chrono::steady_clock::time_point retry{};
    std::chrono::steady_clock::time_point next{};
    // One action in flight at a time: the server owns the outcome, so the
    // receipt is published when the revision moves or the wait expires.
    struct PendingAction {
        bool active{};
        std::string ticket;
        std::string op;
        std::string function;
        std::int64_t before{};
        std::vector<std::string> arguments;
        bool click_retry{};
        bool rescan_retry{};
        bool pack_take{};
        int pack_step{};
        int pack_choice{};
        std::chrono::steady_clock::time_point pack_scan{};
        std::uint64_t rescan_before{};
        std::chrono::steady_clock::time_point deadline{};
    } action;
    bool layout_written{};
    std::uint32_t candidate_index{};
    std::uint32_t candidate_serial{};
    bool thread_verified{};
    bool schema_written{};

    [[nodiscard]] const hand_collector::Layout& layout() const {
        static const hand_collector::Layout value;
        return value;
    }

    [[nodiscard]] hand_collector::Memory memory() const {
        return hand_collector::Memory{&Collector::read_memory, const_cast<Collector*>(this)};
    }

    [[nodiscard]] hand_collector::Walker walker() const {
        return hand_collector::Walker{memory(), layout(), names};
    }

    static bool read_memory(void* user, std::uintptr_t address, void* destination, std::size_t size) {
        auto& self = *static_cast<Collector*>(user);
        if (self.core == nullptr || self.core->read_memory == nullptr || address == 0) return false;
        const AnomalyMutableByteSpanV1 span{static_cast<std::uint8_t*>(destination), size};
        return self.core->read_memory(self.core->user, address, span).code == ANOMALY_STATUS_V1_OK;
    }

    [[nodiscard]] bool is_game_thread() const {
        return framework != nullptr && framework->is_game_thread != nullptr &&
            framework->is_game_thread(framework->user) != 0;
    }

    [[nodiscard]] std::optional<std::uint64_t> tick() const {
        return framework != nullptr && framework->tick_sequence != nullptr
            ? std::optional<std::uint64_t>(framework->tick_sequence(framework->user))
            : std::nullopt;
    }

    // Resolve GObjects once; on failure retry after a short backoff and keep the
    // reason so every receipt can state why it could not read.
    bool ensure_registry() {
        if (registry_ready) return true;
        const auto now = std::chrono::steady_clock::now();
        if (now < retry) return false;
        retry = now + 2s;
        if (signature == nullptr || signature->resolve == nullptr) {
            registry_reason = "signature_service_unavailable";
            return false;
        }
        std::uintptr_t match{};
        if (signature->resolve(signature->user, StringView(kModuleName), StringView(kSectionName),
                               StringView(kObjectsPattern), &match).code != ANOMALY_STATUS_V1_OK) {
            registry_reason = "gobjects_signature_unresolved";
            return false;
        }
        instruction = match;
        std::string reason;
        if (!walker().OpenRegistry(match, registry, reason)) {
            registry_reason = reason;
            return false;
        }
        registry_ready = true;
        registry_reason.clear();
        write_layout();
        return true;
    }

    void write_layout() {
        if (layout_written) return;
        layout_written = true;
        std::ostringstream text;
        text << "{\"source\":\"research.balatro-hand\",\"at_ms\":" << utc_ms()
             << ",\"host\":" << json_quoted(session.filename().string())
             << ",\"module\":" << json_quoted(kModuleName) << ",\"section\":" << json_quoted(kSectionName)
             << ",\"pattern\":" << json_quoted(kObjectsPattern)
             << ",\"gobjects_instruction\":" << json_quoted(hex(instruction))
             << ",\"registry_base\":" << json_quoted(hex(registry.base))
             << ",\"count\":" << registry.count << ",\"max_count\":" << registry.max_count
             << ",\"num_chunks\":" << registry.num_chunks << ",\"chunk_size\":" << registry.chunk_size
             << ",\"item_stride\":" << registry.item_stride
             << ",\"layout\":{\"items\":16,\"max_count\":32,\"count\":36,\"max_chunks\":40,\"num_chunks\":44,"
                "\"chunk_size\":65536,\"item_stride\":24,\"item_object\":0,\"item_serial\":16,"
                "\"object_class\":16,\"object_name\":24,\"object_internal_index\":12,"
                "\"struct_super\":64,\"struct_property_link\":112,\"field_class\":8,\"field_name\":32,"
                "\"property_element_size\":52,\"property_offset\":68,\"property_link_next\":72,"
                "\"struct_property_struct\":112,\"array_property_inner\":120}}\n";
        publish(directory / L"layout.json", text.str());
    }

    // Publish the component's own property table once. Every later field
    // extension (Money, GridBuildings, Plots, ShopCards, strategy slots) is
    // written against names and offsets that came from the live engine, not
    // from the decompiled plugin.
    void write_schema(std::uint32_t index, std::uint32_t serial) {
        if (schema_written) return;
        auto walker = this->walker();
        std::string reason;
        std::uintptr_t component{};
        if (!walker.Object(registry, index, serial, component, reason)) return;
        std::uintptr_t component_class{};
        if (!walker.memory().Get(component + walker.layout().object_class, component_class) || component_class == 0) return;

        std::vector<std::pair<std::string, std::uintptr_t>> nested;
        const auto add_struct = [&nested](const std::string& field, std::uintptr_t structure) {
            for (const auto& entry : nested) if (entry.second == structure) return;
            if (nested.size() < 16) nested.emplace_back(field, structure);
        };
        std::ostringstream fields;
        bool first = true;
        walker.ForEachField(component_class, 4096,
            [&](std::uintptr_t descriptor, const std::string& name, const std::string& type,
                std::int32_t offset, std::int32_t size, std::uint32_t dimension) {
                if (!first) fields << ',';
                first = false;
                fields << "{\"name\":" << json_quoted(name) << ",\"type\":" << json_quoted(type)
                       << ",\"offset\":" << offset << ",\"size\":" << size;
                if (dimension > 1) fields << ",\"array_dim\":" << dimension;
                fields << '}';
                std::uintptr_t structure{};
                if (type == "StructProperty") {
                    if (walker.memory().Get(descriptor + walker.layout().struct_property_struct, structure) && structure)
                        add_struct(name, structure);
                } else if (type == "ArrayProperty") {
                    std::uintptr_t inner{};
                    if (walker.memory().Get(descriptor + walker.layout().array_property_inner, inner) && inner &&
                        walker.FieldClass(inner) == "StructProperty" &&
                        walker.memory().Get(inner + walker.layout().struct_property_struct, structure) && structure) {
                        add_struct(name, structure);
                    }
                }
            }, reason);

        std::ostringstream structs;
        bool first_struct = true;
        for (const auto& entry : nested) {
            std::ostringstream members;
            bool first_member = true;
            std::string ignored;
            walker.ForEachField(entry.second, 512,
                [&](std::uintptr_t, const std::string& name, const std::string& type,
                    std::int32_t offset, std::int32_t size, std::uint32_t dimension) {
                    if (!first_member) members << ',';
                    first_member = false;
                    members << "{\"name\":" << json_quoted(name) << ",\"type\":" << json_quoted(type)
                            << ",\"offset\":" << offset << ",\"size\":" << size;
                    if (dimension > 1) members << ",\"array_dim\":" << dimension;
                    members << '}';
                }, ignored);
            if (!first_struct) structs << ',';
            first_struct = false;
            structs << json_quoted(walker.NameAt(entry.second + walker.layout().object_name))
                    << ":{\"field\":" << json_quoted(entry.first) << ",\"fields\":[" << members.str() << "]}";
        }

        // Function signatures: parameter names, types, and the byte offsets
        // inside the UFunction parm buffer that an invoke has to fill. This is
        // what turns the recorded parameter names into an executable call.
        std::ostringstream functions;
        bool first_function = true;
        std::uintptr_t child{};
        if (walker.memory().Get(component_class + walker.layout().struct_children, child)) {
            for (std::uint32_t depth = 0; child != 0 && depth < 512; ++depth) {
                std::uintptr_t type{};
                std::uintptr_t next_child{};
                const auto kind = walker.memory().Get(child + walker.layout().object_class, type) && type != 0
                    ? walker.NameAt(type + walker.layout().object_name) : std::string{};
                if (kind == "Function") {
                    std::uint32_t flags{};
                    std::uint8_t num_parms{};
                    std::uint16_t parms_size{};
                    std::uint16_t return_offset{};
                    static_cast<void>(walker.memory().Get(child + walker.layout().function_flags, flags));
                    static_cast<void>(walker.memory().Get(child + walker.layout().function_num_parms, num_parms));
                    static_cast<void>(walker.memory().Get(child + walker.layout().function_parms_size, parms_size));
                    static_cast<void>(walker.memory().Get(child + walker.layout().function_return_offset, return_offset));
                    std::ostringstream parameters;
                    bool first_parameter = true;
                    std::string ignored;
                    walker.ForEachField(child, 64,
                        [&](std::uintptr_t, const std::string& name, const std::string& parameter_type,
                            std::int32_t offset, std::int32_t size, std::uint32_t dimension) {
                            if (!first_parameter) parameters << ',';
                            first_parameter = false;
                            parameters << "{\"name\":" << json_quoted(name)
                                       << ",\"type\":" << json_quoted(parameter_type)
                                       << ",\"offset\":" << offset << ",\"size\":" << size;
                            if (dimension > 1) parameters << ",\"array_dim\":" << dimension;
                            parameters << '}';
                        }, ignored);
                    if (!first_function) functions << ',';
                    first_function = false;
                    functions << "{\"name\":" << json_quoted(walker.NameAt(child + walker.layout().object_name))
                              << ",\"num_parms\":" << int(num_parms)
                              << ",\"parms_size\":" << parms_size
                              << ",\"return_offset\":" << return_offset
                              << ",\"flags\":" << flags
                              << ",\"params\":[" << parameters.str() << "]}";
                }
                if (!walker.memory().Get(child + walker.layout().ufield_next, next_child) || next_child == child) break;
                child = next_child;
            }
        }

        std::ostringstream text;
        text << "{\"source\":\"research.balatro-hand\",\"at_ms\":" << utc_ms()
             << ",\"host\":" << json_quoted(session.filename().string())
             << ",\"component_class\":" << json_quoted(walker.NameAt(component_class + walker.layout().object_name))
             << ",\"fields\":[" << fields.str() << "]"
             << ",\"structs\":{" << structs.str() << "}"
             << ",\"functions\":[" << functions.str() << "]}\n";
        if (publish(directory / L"schema.json", text.str())) schema_written = true;
    }

    // Publish one reply: the evidence artifact first, then the status token, so
    // a consumer that sees the token also sees a complete artifact. A document
    // that fails the structural check is replaced by a minimal valid one: a
    // consumer must never receive text it cannot parse.
    void reply(const std::string& ticket, const std::string& status, const std::string& artifact) {
        std::string document = artifact;
        std::string token = status;
        if (!json_balanced(document)) {
            document = "{\"source\":\"research.balatro-hand\",\"ticket\":" + json_quoted(ticket) +
                ",\"op\":\"hand_read\",\"status\":\"internal_json_error\",\"read_state\":\"parse_failed\"}\n";
            token = "internal_json_error";
        }
        if (!publish(directory / (ticket + ".json"), document)) return;
        publish(directory / (ticket + ".status"), token);
    }

    template <class T>
    static bool read_scalar(const hand_collector::Walker& walker, std::uintptr_t structure, std::uintptr_t object,
                            const char* name, T& value) {
        hand_collector::Field field;
        std::string why;
        if (!walker.FindField(structure, name, field, why)) return false;
        return walker.memory().Get(object + static_cast<std::uintptr_t>(field.offset), value);
    }

    struct ArrayShape {
        hand_collector::Field field;
        std::uintptr_t element{};
        std::int32_t size{};
    };
    static bool array_shape(const hand_collector::Walker& walker, std::uintptr_t structure, const char* name,
                            ArrayShape& shape) {
        std::string why;
        if (!walker.FindField(structure, name, shape.field, why)) return false;
        if (walker.FieldClass(shape.field.descriptor) != "ArrayProperty") return false;
        std::uintptr_t inner{};
        if (!walker.memory().Get(shape.field.descriptor + walker.layout().array_property_inner, inner) || inner == 0)
            return false;
        if (walker.FieldClass(inner) != "StructProperty") return false;
        if (!walker.memory().Get(inner + walker.layout().property_element_size, shape.size) || shape.size <= 0)
            return false;
        return walker.memory().Get(inner + walker.layout().struct_property_struct, shape.element) && shape.element != 0;
    }

    // A shop request carries the configuration name it expected, as an FName.
    bool fname_for(const std::string& text, std::uint32_t& id) {
        id = 0;
        if (names == nullptr || names->struct_size < offsetof(AnomalyUe5NamesServiceV1, find_utf8)
            + sizeof(names->find_utf8) || names->find_utf8 == nullptr) {
            return false;
        }
        const auto status = names->find_utf8(names->user, StringView(text), &id);
        return status.code == ANOMALY_STATUS_V1_OK && id != 0;
    }

    bool find_clickable(const char* pattern, int wanted,
                        AnomalyNteUiButtonSnapshotV1& found) {
        if (ui == nullptr) {
            ui = anomaly::sdk::Host(host)
                .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        }
        if (ui == nullptr || ui->status == nullptr || ui->button_at == nullptr) return false;
        AnomalyNteUiButtonsStatusV1 status{sizeof(status)};
        if (ui->status(ui->user, &status).code || status.catalog_sequence == 0) return false;
        int seen{};
        const auto count = status.button_count < 1024 ? status.button_count : 1024u;
        for (std::uint32_t index = 0; index < count; ++index) {
            AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
            if (ui->button_at(ui->user, status.catalog_sequence, index, &button).code) continue;
            if (button.category != ANOMALY_NTE_UI_BUTTON_CATEGORY_V1_CLICKABLE) continue;
            const std::string name(button.name);
            const std::string text(button.text);
            if (name.find(pattern) == std::string::npos && text.find(pattern) == std::string::npos) continue;
            if (seen++ != wanted) continue;
            found = button;
            return true;
        }
        return false;
    }

    bool click_button(AnomalyNteUiButtonSnapshotV1& button) {
        AnomalyNteUiButtonClickRequestV1 click{sizeof(click), 0, button.button};
        AnomalyGenerationHandleV1 request{};
        return ui != nullptr && ui->request_click != nullptr &&
            ui->request_click(ui->user, &click, &request).code == 0;
    }

    // Like find_clickable but ignores the category: some targets (the hand
    // cards a pack option asks you to point at) are reported as blocked and can
    // only be reached with a forced click.
    bool find_any(const char* pattern, int wanted, AnomalyNteUiButtonSnapshotV1& found) {
        if (ui == nullptr) {
            ui = anomaly::sdk::Host(host)
                .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        }
        if (ui == nullptr || ui->status == nullptr || ui->button_at == nullptr) return false;
        AnomalyNteUiButtonsStatusV1 status{sizeof(status)};
        if (ui->status(ui->user, &status).code || status.catalog_sequence == 0) return false;
        int seen{};
        const auto count = status.button_count < 1024 ? status.button_count : 1024u;
        for (std::uint32_t index = 0; index < count; ++index) {
            AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
            if (ui->button_at(ui->user, status.catalog_sequence, index, &button).code) continue;
            const std::string name(button.name);
            const std::string text(button.text);
            if (name.find(pattern) == std::string::npos && text.find(pattern) == std::string::npos) continue;
            if (seen++ != wanted) continue;
            found = button;
            return true;
        }
        return false;
    }

    bool click_forced(AnomalyNteUiButtonSnapshotV1& button) {
        if (ui == nullptr || ui->request_click == nullptr) return false;
        AnomalyNteUiButtonClickRequestV1 click{sizeof(click),
                                               ANOMALY_NTE_UI_BUTTON_CLICK_V1_FORCE, button.button};
        AnomalyGenerationHandleV1 request{};
        return ui->request_click(ui->user, &click, &request).code == 0;
    }

    // Click the nth clickable control whose name or text contains the pattern,
    // in catalog order. Pack cards are unnamed controls, so their order in the
    // catalog is what ties them to the ordered PendingPackCards list.
    const char* click_nth(const std::string& pattern, int wanted, std::string& why) {
        if (ui == nullptr) {
            ui = anomaly::sdk::Host(host)
                .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        }
        if (ui == nullptr || ui->status == nullptr || ui->button_at == nullptr ||
            ui->request_click == nullptr) {
            why = "ui_buttons_unavailable";
            return nullptr;
        }
        AnomalyNteUiButtonsStatusV1 status{sizeof(status)};
        if (ui->status(ui->user, &status).code || status.catalog_sequence == 0) {
            why = "catalog_unavailable";
            return nullptr;
        }
        int seen{};
        const auto count = status.button_count < 1024 ? status.button_count : 1024u;
        for (std::uint32_t index = 0; index < count; ++index) {
            AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
            if (ui->button_at(ui->user, status.catalog_sequence, index, &button).code) continue;
            if (button.category != ANOMALY_NTE_UI_BUTTON_CATEGORY_V1_CLICKABLE) continue;
            const std::string name(button.name);
            const std::string text(button.text);
            if (name.find(pattern) == std::string::npos && text.find(pattern) == std::string::npos) continue;
            if (seen++ != wanted) continue;
            AnomalyNteUiButtonClickRequestV1 click{sizeof(click), 0, button.button};
            AnomalyGenerationHandleV1 request{};
            if (ui->request_click(ui->user, &click, &request).code) {
                why = "click_refused";
                return nullptr;
            }
            why.clear();
            return "click_sent";
        }
        why = "match_not_found";
        return nullptr;
    }

    // Click one catalog entry by index. Pack cards are unnamed controls, so
    // text matching cannot separate them; the catalog index can.
    const char* click_index(int index, std::string& why) {
        if (ui == nullptr) {
            ui = anomaly::sdk::Host(host)
                .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        }
        if (ui == nullptr || ui->status == nullptr || ui->button_at == nullptr ||
            ui->request_click == nullptr) {
            why = "ui_buttons_unavailable";
            return nullptr;
        }
        AnomalyNteUiButtonsStatusV1 status{sizeof(status)};
        if (ui->status(ui->user, &status).code || status.catalog_sequence == 0) {
            why = "catalog_unavailable";
            return nullptr;
        }
        if (index < 0 || static_cast<std::uint32_t>(index) >= status.button_count) {
            why = "index_out_of_range";
            return nullptr;
        }
        AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
        if (ui->button_at(ui->user, status.catalog_sequence, static_cast<std::uint32_t>(index),
                          &button).code) {
            why = "button_unreadable";
            return nullptr;
        }
        if (button.category != ANOMALY_NTE_UI_BUTTON_CATEGORY_V1_CLICKABLE) {
            why = "button_not_clickable";
            return nullptr;
        }
        AnomalyNteUiButtonClickRequestV1 click{sizeof(click), 0, button.button};
        AnomalyGenerationHandleV1 request{};
        if (ui->request_click(ui->user, &click, &request).code) {
            why = "click_refused";
            return nullptr;
        }
        why.clear();
        return "click_sent";
    }

    // Force a fresh scan, then dump. The catalog does not refresh on its own
    // when the page changes, so a click that opened a pack leaves a stale one.
    bool rescan_controls(std::string& why) {
        if (ui == nullptr) {
            ui = anomaly::sdk::Host(host)
                .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        }
        if (ui == nullptr || ui->status == nullptr || ui->request_scan == nullptr) {
            why = "ui_buttons_unavailable";
            return false;
        }
        AnomalyNteUiButtonsStatusV1 before{sizeof(before)};
        if (ui->status(ui->user, &before).code) { why = "catalog_status_failed"; return false; }
        AnomalyGenerationHandleV1 request{};
        if (ui->request_scan(ui->user, &request).code) { why = "scan_refused"; return false; }
        for (int attempt = 0; attempt < 40; ++attempt) {
            Sleep(50);
            AnomalyNteUiButtonsStatusV1 now{sizeof(now)};
            if (ui->status(ui->user, &now).code) continue;
            if (now.button_count != 0 && now.catalog_sequence != before.catalog_sequence) {
                return dump_controls(why);
            }
        }
        why = "scan_timeout";
        return false;
    }

    // Write the host's current catalog to ui-controls.json: index, category,
    // name and text for every control it scanned.
    bool dump_controls(std::string& why) {
        if (ui == nullptr) {
            ui = anomaly::sdk::Host(host)
                .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        }
        if (ui == nullptr || ui->status == nullptr || ui->button_at == nullptr) {
            why = "ui_buttons_unavailable";
            return false;
        }
        AnomalyNteUiButtonsStatusV1 status{sizeof(status)};
        if (ui->status(ui->user, &status).code) { why = "catalog_status_failed"; return false; }
        if (status.catalog_sequence == 0 || status.button_count == 0) {
            AnomalyGenerationHandleV1 request{};
            if (ui->request_scan(ui->user, &request).code) { why = "scan_refused"; return false; }
            why = "scan_requested";
            return false;
        }
        std::ostringstream text;
        text << "{\"catalog\":" << status.catalog_sequence
             << ",\"buttons\":" << status.button_count
             << ",\"clickable\":" << status.clickable_count << ",\"items\":[";
        const auto count = status.button_count < 1024 ? status.button_count : 1024u;
        bool first = true;
        for (std::uint32_t index = 0; index < count; ++index) {
            AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
            if (ui->button_at(ui->user, status.catalog_sequence, index, &button).code) continue;
            if (!first) text << ',';
            first = false;
            text << "{\"index\":" << index
                 << ",\"category\":" << button.category
                 << ",\"name\":" << json_quoted(button.name)
                 << ",\"text\":" << json_quoted(button.text) << '}';
        }
        text << "]}\n";
        if (!publish(directory / L"ui-controls.json", text.str())) { why = "publish_failed"; return false; }
        return true;
    }

    // Click the single clickable control whose text or name contains the
    // needle. The catalog is the host's scan; no cursor or screen position is
    // involved, so this works while the game window is in the background.
    const char* click_text(const std::string& needle, std::string& why) {
        // The service may be published after this plugin starts, so it is
        // re-queried on demand instead of being captured once at load.
        if (ui == nullptr) {
            ui = anomaly::sdk::Host(host)
                .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        }
        if (ui == nullptr || ui->status == nullptr || ui->button_at == nullptr ||
            ui->request_click == nullptr || ui->request_scan == nullptr) {
            why = "ui_buttons_unavailable";
            return nullptr;
        }
        AnomalyNteUiButtonsStatusV1 status{sizeof(status)};
        if (ui->status(ui->user, &status).code) { why = "catalog_status_failed"; return nullptr; }
        if (status.catalog_sequence == 0 || status.button_count == 0) {
            AnomalyGenerationHandleV1 request{};
            if (ui->request_scan(ui->user, &request).code) { why = "scan_refused"; return nullptr; }
            why = "scan_requested";
            return nullptr;
        }
        const auto count = status.button_count < 512 ? status.button_count : 512u;
        for (std::uint32_t index = 0; index < count; ++index) {
            AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
            if (ui->button_at(ui->user, status.catalog_sequence, index, &button).code) continue;
            if (button.category != ANOMALY_NTE_UI_BUTTON_CATEGORY_V1_CLICKABLE) continue;
            const std::string text(button.text);
            const std::string name(button.name);
            if (text.find(needle) == std::string::npos && name.find(needle) == std::string::npos) continue;
            AnomalyNteUiButtonClickRequestV1 click{sizeof(click), 0, button.button};
            AnomalyGenerationHandleV1 request{};
            if (ui->request_click(ui->user, &click, &request).code) {
                why = "click_refused";
                return nullptr;
            }
            why.clear();
            return "click_sent";
        }
        why = "control_not_found";
        return nullptr;
    }

    // Resolve a UFunction object by name from the class's Children chain.
    std::uintptr_t find_function(std::uintptr_t component_class, const char* name) const {
        auto walker = this->walker();
        std::uintptr_t child{};
        if (!walker.memory().Get(component_class + walker.layout().struct_children, child)) return 0;
        for (std::uint32_t depth = 0; child != 0 && depth < 512; ++depth) {
            std::uintptr_t type{};
            std::uintptr_t next_child{};
            if (walker.memory().Get(child + walker.layout().object_class, type) && type != 0 &&
                walker.NameAt(type + walker.layout().object_name) == "Function" &&
                walker.NameAt(child + walker.layout().object_name) == name) {
                return child;
            }
            if (!walker.memory().Get(child + walker.layout().ufield_next, next_child) || next_child == child) break;
            child = next_child;
        }
        return 0;
    }

    // Invoke a zero-argument UFUNCTION on the component. The buffer is sized
    // from the function's own ParmsSize, so the call follows the engine's real
    // layout instead of a compiled-in guess. These functions only read.
    void ensure_services() {
        if (core != nullptr && events != nullptr && objects != nullptr && names != nullptr &&
            framework != nullptr) {
            return;
        }
        anomaly::sdk::Host services(host);
        if (core == nullptr) core = services.Query<AnomalyCoreServiceV1>(ANOMALY_CORE_SERVICE_V1_ID).get();
        if (events == nullptr) {
            events = services.Query<AnomalyUe5ProcessEventServiceV1>(
                ANOMALY_UE5_PROCESS_EVENT_SERVICE_V1_ID).get();
        }
        if (objects == nullptr) {
            objects = services.Query<AnomalyUe5ObjectsServiceV1>(ANOMALY_UE5_OBJECTS_SERVICE_V1_ID).get();
        }
        if (names == nullptr) {
            names = services.Query<AnomalyUe5NamesServiceV1>(ANOMALY_UE5_NAMES_SERVICE_V1_ID).get();
        }
        if (framework == nullptr) {
            framework = services.Query<AnomalyUe5FrameworkServiceV1>(
                ANOMALY_UE5_FRAMEWORK_SERVICE_V1_ID).get();
        }
    }

    bool call_no_args(std::uint32_t index, std::uint32_t serial, const char* name,
                      std::vector<unsigned char>& buffer, std::string& why,
                      const std::function<void(std::vector<unsigned char>&)>& fill = {},
                      std::size_t expected_size = 0) {
        ensure_services();
        if (events == nullptr || events->invoke == nullptr || objects == nullptr) {
            why = "process_event_unavailable";
            return false;
        }
        AnomalyUe5ObjectSnapshotV1 entry{sizeof(entry)};
        if (objects->snapshot_at(objects->user, index, &entry).code || !entry.handle.id) {
            why = "candidate_unavailable";
            return false;
        }
        const auto path = std::string("/Script/HTGame.HTBalatroLikeComponent.") + name;
        AnomalyGenerationHandleV1 function{};
        if (objects->find_exact(objects->user, StringView(path), &function).code || !function.id) {
            why = "function_unresolved";
            return false;
        }
        auto walker = this->walker();
        std::uintptr_t component{};
        if (!walker.Object(registry, index, serial, component, why)) return false;
        std::uintptr_t component_class{};
        if (!walker.memory().Get(component + walker.layout().object_class, component_class) ||
            component_class == 0) {
            why = "class_unreadable";
            return false;
        }
        const auto address = find_function(component_class, name);
        std::uint16_t parms_size{};
        if (address == 0 ||
            !walker.memory().Get(address + walker.layout().function_parms_size, parms_size)) {
            why = "parms_unreadable";
            return false;
        }
        if (expected_size && parms_size != expected_size) {
            why = "parameter_size_mismatch";
            return false;
        }
        buffer.assign(parms_size, 0);
        if (fill) fill(buffer);
        const auto status = events->invoke(events->user, entry.handle, function, buffer.data(), buffer.size());
        if (status.code) {
            why = "invoke_failed_" + std::to_string(status.code);
            return false;
        }
        return true;
    }

    bool joker_sale_quote(std::uint32_t index, std::uint32_t serial, const unsigned char* id,
                         bool& allowed, std::int32_t& price, std::string& why) {
        const auto put_id = [id](std::vector<unsigned char>& params) { std::memcpy(params.data(), id, 16); };
        std::vector<unsigned char> params;
        if (!call_no_args(index, serial, "CanSellJoker", params, why, put_id, 17)) return false;
        allowed = params[16] != 0;
        price = -1;
        if (!allowed) return true;
        if (!call_no_args(index, serial, "GetJokerSellPrice", params, why, put_id, 20)) return false;
        std::memcpy(&price, params.data() + 16, sizeof(price));
        return price >= 0;
    }

    // Reads the component's own storage for the fields this trainer needs. A
    // field the engine does not export stays absent; nothing is defaulted.
    std::string snapshot_json(std::uint32_t index, std::uint32_t serial) {
        auto walker = this->walker();
        std::string reason;
        std::uintptr_t component{};
        if (!walker.Object(registry, index, serial, component, reason)) return {};
        std::uintptr_t component_class{};
        if (!walker.memory().Get(component + walker.layout().object_class, component_class) || component_class == 0)
            return {};

        std::ostringstream text;
        text << '{';
        bool first = true;
        const auto begin = [&](const char* key) {
            if (!first) text << ',';
            first = false;
            text << json_quoted(key) << ':';
        };
        begin("pack_confirm_by_id_version");
        text << 2;
        if(ipc && ipc->invoke_async) {begin("citypaver_traffic_version");text << 1;}
        begin("joker_sale_quote_version");
        text << 1;
        begin("joker_reorder_version");
        text << 1;
        // NaN and infinities are not JSON numbers; an unset float is reported
        // as null rather than as a token a consumer cannot parse.
        const auto emit_real = [&text](double value) {
            if (!std::isfinite(value)) { text << "null"; return; }
            text << value;
        };
        // Revision and legality come from the component itself: zero-argument
        // read-only predicates, so "can I skip" is the engine's answer rather
        // than a rule this reader re-derived.
        {
            std::vector<unsigned char> buffer;
            std::string why;
            if (call_no_args(index, serial, "GetSnapshotRevision", buffer, why) && buffer.size() >= 8) {
                std::int64_t revision{};
                std::memcpy(&revision, buffer.data(), sizeof(revision));
                begin("revision");
                text << revision;
            }
            begin("legal");
            text << '{';
            bool first_legal = true;
            std::string failures;
            for (const auto* name : {"CanSkipCurrentBlind", "CanFinishCurrentBlind",
                                     "CanDiscardHandCards", "CanReorderJokers", "CanSelectRunConfig",
                                     "IsPendingPackSelection", "IsPendingPhantomPack"}) {
                if (!call_no_args(index, serial, name, buffer, why) || buffer.empty()) {
                    if (!failures.empty()) failures += ',';
                    failures += json_quoted(std::string(name) + ":" + why);
                    continue;
                }
                if (!first_legal) text << ',';
                first_legal = false;
                text << json_quoted(name) << ':' << (buffer[0] != 0 ? "true" : "false");
            }
            text << '}';
            if (!failures.empty()) {
                begin("invoke_failed");
                text << '[' << failures << ']';
            }
        }
        std::int32_t number{};
        std::uint8_t code{};
        float real{};
        for (const auto& entry : std::initializer_list<std::pair<const char*, const char*>>{
                 {"Money", "Money"}, {"TotalScore", "TotalScore"},
                 {"CurrentBlindScore", "CurrentBlindScore"}, {"BlindTargetScore", "BlindTargetScore"},
                 {"UnassignedTraffic", "UnassignedTraffic"},
                 {"CurrentFloor", "CurrentFloor"}, {"PlaysLeft", "PlaysLeft"}, {"DiscardsLeft", "DiscardsLeft"},
                 {"TotalBlindsCleared", "TotalBlindsCleared"}, {"ShopRerollSpent", "ShopRerollSpent"},
                 {"SyncedShopRerollCost", "SyncedShopRerollCost"}, {"SyncedEffectiveMaxJokers", "SyncedEffectiveMaxJokers"}}) {
            if (read_scalar(walker, component_class, component, entry.first, number)) {
                begin(entry.second);
                text << number;
            }
        }
        const bool phase_known = read_scalar(walker, component_class, component, "CurrentPhase", code);
        const bool shopping = phase_known && code == 4;
        const bool playing = phase_known && code == 2;
        if (phase_known) { begin("CurrentPhase"); text << int(code); }
        if (playing) {
            std::vector<unsigned char> result;
            std::string why;
            if (call_no_args(index, serial, "GetHandSizeLimit", result, why, {}, sizeof(number))) {
                std::memcpy(&number, result.data(), sizeof(number));
                if (number > 0 && number <= static_cast<std::int32_t>(hand_collector::kMaximumHandCards)) {
                    begin("HandSizeLimit");
                    text << number;
                }
            }
        }
        if (read_scalar(walker, component_class, component, "CurrentBlindType", code)) { begin("CurrentBlindType"); text << int(code); }
        if (read_scalar(walker, component_class, component, "CurrentBlindChips", real)) { begin("CurrentBlindChips"); emit_real(real); }
        if (read_scalar(walker, component_class, component, "CurrentBlindMult", real)) { begin("CurrentBlindMult"); emit_real(real); }
        if (read_scalar(walker, component_class, component, "SyncedShopDiscount", real)) { begin("SyncedShopDiscount"); emit_real(real); }
        // Open-pack state. The pack id/config appear when a pack is opened and
        // the pick count says how many choices remain.
        {
            std::int32_t picks{};
            if (read_scalar(walker, component_class, component, "PendingPackPickCount", picks)) {
                begin("PendingPackPickCount");
                text << picks;
            }
            unsigned char phantom{};
            if (read_scalar(walker, component_class, component, "bPendingPhantomPack", phantom)) {
                begin("bPendingPhantomPack");
                text << (phantom ? "true" : "false");
            }
            hand_collector::Field field;
            std::string ignored;
            if (walker.FindField(component_class, "PendingPackConfigID", field, ignored)) {
                hand_collector::NameValue name{};
                if (walker.memory().Get(component + static_cast<std::uintptr_t>(field.offset), name)) {
                    begin("PendingPackConfigID");
                    text << json_quoted(walker.NameBase(name));
                }
            }
            if (walker.FindField(component_class, "PendingPackID", field, ignored)) {
                unsigned char bytes[16]{};
                if (walker.memory().Raw(component + static_cast<std::uintptr_t>(field.offset),
                                        bytes, sizeof(bytes))) {
                    begin("PendingPackID");
                    text << json_quoted(hand_collector::detail::GuidWords(bytes));
                }
            }
        }
        // Plot offers: which cells this visit sells, and the price per type.
        // CityPaver reads ShopPlotCandidates as Cell{int32 x, y}.
        {
            hand_collector::Field field;
            std::string ignored;
            if (walker.FindField(component_class, "ShopPlotPurchaseCount", field, ignored)) {
                std::int32_t count{};
                if (walker.memory().Get(component + static_cast<std::uintptr_t>(field.offset), count)) {
                    begin("ShopPlotPurchaseCount");
                    text << count;
                }
            }
            if (walker.FindField(component_class, "ShopPlotCandidates", field, ignored)) {
                std::uintptr_t data{};
                std::int32_t count{};
                const auto base = component + static_cast<std::uintptr_t>(field.offset);
                if (walker.memory().Get(base, data) &&
                    walker.memory().Get(base + 8, count) && count >= 0 && count <= 64 &&
                    data != 0) {
                    begin("ShopPlotCandidates");
                    text << '[';
                    for (std::int32_t index = 0; index < count; ++index) {
                        std::int32_t x{};
                        std::int32_t y{};
                        const auto element = data + static_cast<std::uintptr_t>(index) * 8;
                        if (!walker.memory().Get(element, x) || !walker.memory().Get(element + 4, y)) break;
                        if (index) text << ',';
                        text << "{\"X\":" << x << ",\"Y\":" << y << '}';
                    }
                    text << ']';
                }
            }
            if (walker.FindField(component_class, "SyncedPlotPurchaseCosts", field, ignored)) {
                std::uintptr_t data{};
                std::int32_t count{};
                const auto base = component + static_cast<std::uintptr_t>(field.offset);
                if (walker.memory().Get(base, data) &&
                    walker.memory().Get(base + 8, count) && count >= 0 && count <= 64 &&
                    data != 0) {
                    begin("SyncedPlotPurchaseCosts");
                    text << '[';
                    for (std::int32_t index = 0; index < count; ++index) {
                        std::int32_t price{};
                        if (!walker.memory().Get(data + static_cast<std::uintptr_t>(index) * 4, price)) break;
                        if (index) text << ',';
                        text << price;
                    }
                    text << ']';
                }
            }
        }
        // Shop readiness and its generation id: a stale generation means the
        // offers were replaced, so a purchase request would target nothing.
        {
            unsigned char flag{};
            if (read_scalar(walker, component_class, component, "bShopStateReady", flag)) {
                begin("bShopStateReady");
                text << (flag ? "true" : "false");
            }
            hand_collector::Field generation;
            std::string why;
            unsigned char bytes[16]{};
            if (walker.FindField(component_class, "ShopGenerationID", generation, why) &&
                walker.memory().Raw(component + static_cast<std::uintptr_t>(generation.offset), bytes, sizeof(bytes))) {
                begin("ShopGenerationID");
                text << json_quoted(hand_collector::detail::GuidWords(bytes));
            }
        }

        // Board, plots, strategy slots and shop rows. Each row carries only the
        // columns this build actually exports.
        const auto row_number = [&](const hand_collector::Walker& w, std::uintptr_t element, std::uintptr_t structure,
                                    const char* name, std::int32_t& value, const std::string& why_unused) {
            hand_collector::Field field;
            std::string ignored = why_unused;
            return w.FindField(structure, name, field, ignored) &&
                w.memory().Get(element + static_cast<std::uintptr_t>(field.offset), value);
        };
        // A board slot and a strategy slot both embed a full card instance; the
        // row carries that card's identity so a consumer never has to join by
        // position alone.
        const auto emit_nested_card = [&](std::uintptr_t element, std::uintptr_t element_struct,
                                          const char* field_name) {
            hand_collector::Field container;
            std::string ignored;
            if (!walker.FindField(element_struct, field_name, container, ignored)) return;
            if (walker.FieldClass(container.descriptor) != "StructProperty") return;
            std::uintptr_t nested{};
            if (!walker.memory().Get(container.descriptor + walker.layout().struct_property_struct, nested) || nested == 0)
                return;
            const auto base = element + static_cast<std::uintptr_t>(container.offset);
            hand_collector::Field card;
            if (walker.FindField(nested, "CardID", card, ignored)) {
                hand_collector::NameValue name{};
                if (walker.memory().Get(base + static_cast<std::uintptr_t>(card.offset), name))
                    text << ",\"card\":" << json_quoted(walker.NameBase(name));
            }
            hand_collector::Field guid;
            if (walker.FindField(nested, "InstanceID", guid, ignored)) {
                unsigned char bytes[16]{};
                if (walker.memory().Raw(base + static_cast<std::uintptr_t>(guid.offset), bytes, sizeof(bytes))) {
                    text << ",\"id\":" << json_quoted(hand_collector::detail::GuidWords(bytes));
                    if (shopping && std::strcmp(field_name, "Card") == 0) {
                        bool allowed{};
                        std::int32_t price{-1};
                        if (joker_sale_quote(index, serial, bytes, allowed, price, ignored)) {
                            text << ",\"can_sell\":" << (allowed ? "true" : "false");
                            if (allowed) text << ",\"sell_price\":" << price;
                        } else text << ",\"sell_quote_error\":" << json_quoted(ignored.empty() ? "invalid_price" : ignored);
                    }
                }
            }
        };
        const auto emit_rows = [&](const char* name, const char* key,
                                   const std::initializer_list<const char*>& columns,
                                   const char* nested_card, std::uint32_t limit,
                                   std::uint32_t maximum_count = hand_collector::kMaximumHandCards) {
            ArrayShape shape;
            if (!array_shape(walker, component_class, name, shape)) return;
            hand_collector::ArrayHeader header;
            std::string why;
            if (!walker.ReadArray(component, shape.field.offset, header, why, maximum_count)) return;
            begin(key);
            text << '[';
            const std::uint32_t count = static_cast<std::uint32_t>(header.count);
            for (std::uint32_t position = 0; position < count && position < limit; ++position) {
                const auto element = header.data + static_cast<std::uintptr_t>(position) *
                    static_cast<std::uintptr_t>(shape.size);
                if (position) text << ',';
                text << "{";
                bool first_column = true;
                for (const auto* column : columns) {
                    hand_collector::Field field;
                    std::string ignored;
                    if (!walker.FindField(shape.element, column, field, ignored)) continue;
                    const auto address = element + static_cast<std::uintptr_t>(field.offset);
                    const auto type = walker.FieldClass(field.descriptor);
                    if (!first_column) text << ',';
                    first_column = false;
                    text << json_quoted(column) << ':';
                    if (type == "IntProperty") {
                        std::int32_t value{};
                        if (walker.memory().Get(address, value)) text << value; else text << "null";
                    } else if (type == "FloatProperty") {
                        float value{};
                        if (walker.memory().Get(address, value)) emit_real(value); else text << "null";
                    } else if (type == "DoubleProperty") {
                        double value{};
                        if (walker.memory().Get(address, value)) emit_real(value); else text << "null";
                    } else if (type == "BoolProperty") {
                        unsigned char value{};
                        if (walker.memory().Get(address, value)) text << (value ? "true" : "false"); else text << "null";
                    } else if (type == "EnumProperty") {
                        unsigned char value{};
                        if (walker.memory().Get(address, value)) text << int(value); else text << "null";
                    } else if (type == "NameProperty") {
                        hand_collector::NameValue value{};
                        if (walker.memory().Get(address, value)) text << json_quoted(walker.NameBase(value)); else text << "null";
                    } else if (type == "StructProperty") {
                        // A GUID column is the identity a purchase or placement
                        // request needs, so it is published in the same word
                        // order the trainer already uses for card instances.
                        std::uintptr_t structure{};
                        unsigned char bytes[16]{};
                        if (walker.memory().Get(field.descriptor + walker.layout().struct_property_struct, structure) &&
                            structure != 0 &&
                            walker.NameAt(structure + walker.layout().object_name) == "Guid" &&
                            walker.memory().Raw(address, bytes, sizeof(bytes))) {
                            text << json_quoted(hand_collector::detail::GuidWords(bytes));
                        } else {
                            text << "null";   // nested structs are not flattened here
                        }
                    } else {
                        text << "null";   // containers are not flattened here
                    }
                }
                if (nested_card != nullptr) emit_nested_card(element, shape.element, nested_card);
                text << "}";
            }
            text << ']';
        };
        emit_rows("GridBuildings", "GridBuildings", {"GridX", "GridY", "UpgradeLevel", "PlayCountInBlind", "OwnFlow", "CarriedFlow", "ReceivedTrafficFlow", "AccumulatedFlow", "LastSettlementScore", "SettlementCountThisRound", "bIsSettledThisBlind"}, "Building", 256);
        // Legal placement cells. The Set form (AvailableGridCells) is not
        // decoded; the synced array carries the same coordinates.
        emit_rows("SyncedAvailableGridCells", "AvailableCells", {"X", "Y"}, nullptr, 256);
        emit_rows("Plots", "Plots", {"GridX", "GridY", "PlotType", "bIsLocked", "bBossBlocked",
                                     "bPermanentlyBlocked", "bPlayerPurchased"}, nullptr, 512);
        emit_rows("Jokers", "Jokers", {"SlotIndex", "Rarity", "UpgradeLevel"}, "Card",
                  kMaximumSnapshotArrayCount, kMaximumSnapshotArrayCount);
        emit_rows("ShopCards", "ShopCards", {"InstanceID", "CardID", "ShopFinalPrice", "UpgradeLevel"}, nullptr, 32);
        emit_rows("ShopCouponOffers", "ShopCouponOffers", {"OfferId", "ContentID", "FinalPrice"}, nullptr, 32);

        // Whole-struct views: each field the engine exports, read straight from
        // the component's storage. This is the blind/level surface a planner
        // needs (act, skip tags, boss, hand size, per-blind counters).
        // One typed writer shared by struct members and array rows. A container
        // or a nested struct this reader does not flatten is written as null
        // rather than as a fabricated value.
        std::function<void(std::uintptr_t, std::uintptr_t, std::uint32_t, std::uint32_t)> emit_array_value;
        std::function<void(std::uintptr_t, std::uintptr_t, int)> emit_object_value;
        const auto write_value = [&](std::uintptr_t descriptor, std::uintptr_t address,
                                     const std::string& type, std::int32_t size) {
            if (type == "IntProperty") {
                std::int32_t value{};
                if (walker.memory().Get(address, value)) text << value; else text << "null";
            } else if (type == "Int64Property") {
                std::int64_t value{};
                if (walker.memory().Get(address, value)) text << value; else text << "null";
            } else if (type == "FloatProperty") {
                float value{};
                if (walker.memory().Get(address, value)) emit_real(value); else text << "null";
            } else if (type == "DoubleProperty") {
                double value{};
                if (walker.memory().Get(address, value)) emit_real(value); else text << "null";
            } else if (type == "BoolProperty") {
                unsigned char value{};
                if (walker.memory().Get(address, value)) text << (value ? "true" : "false"); else text << "null";
            } else if (type == "EnumProperty" || type == "ByteProperty") {
                unsigned char value{};
                if (walker.memory().Get(address, value)) text << int(value); else text << "null";
            } else if (type == "NameProperty") {
                hand_collector::NameValue value{};
                if (walker.memory().Get(address, value)) text << json_quoted(walker.NameBase(value)); else text << "null";
            } else if (type == "StructProperty") {
                std::uintptr_t nested{};
                unsigned char bytes[16]{};
                if (size == 16 && walker.memory().Get(descriptor + walker.layout().struct_property_struct, nested) &&
                    nested != 0 && walker.NameAt(nested + walker.layout().object_name) == "Guid" &&
                    walker.memory().Raw(address, bytes, sizeof(bytes))) {
                    text << json_quoted(hand_collector::detail::GuidWords(bytes));
                } else {
                    emit_object_value(descriptor, address, 1);
                }
            } else if (type == "ArrayProperty") {
                emit_array_value(address, descriptor, 32, 24);
            } else {
                text << "null";
            }
        };

        // One level of nested struct, so a board slot's embedded card (and its
        // AttachEffects) is visible without a per-type table.
        emit_object_value = [&](std::uintptr_t descriptor, std::uintptr_t address, int depth) {
            std::uintptr_t structure{};
            if (depth > 2 ||
                !walker.memory().Get(descriptor + walker.layout().struct_property_struct, structure) ||
                structure == 0) {
                text << "null";
                return;
            }
            text << '{';
            bool first_member = true;
            std::string ignored;
            walker.ForEachField(structure, 64,
                [&](std::uintptr_t member, const std::string& name, const std::string& type,
                    std::int32_t offset, std::int32_t size, std::uint32_t) {
                    if (!first_member) text << ',';
                    first_member = false;
                    text << json_quoted(name) << ':';
                    const auto member_address = address + static_cast<std::uintptr_t>(offset);
                    if (type == "StructProperty" && size != 16) {
                        emit_object_value(member, member_address, depth + 1);
                    } else {
                        write_value(member, member_address, type, size);
                    }
                }, ignored);
            text << '}';
        };

        // Arrays are decoded by element type: numbers, names, or full struct
        // rows. This covers the settlement breakdown, coupons, plot candidates
        // and pack offers without a per-field column table.
        emit_array_value = [&](std::uintptr_t array_address, std::uintptr_t array_descriptor,
                                          std::uint32_t rows, std::uint32_t fields) {
            std::uintptr_t inner{};
            hand_collector::ArrayHeader header;
            if (!walker.memory().Get(array_descriptor + walker.layout().array_property_inner, inner) || inner == 0 ||
                !walker.memory().Get(array_address, header) || header.count < 0 || header.capacity < header.count ||
                static_cast<std::uint32_t>(header.count) > kMaximumSnapshotArrayCount ||
                (header.count > 0 && header.data == 0)) {
                text << "null";
                return;
            }
            const auto inner_class = walker.FieldClass(inner);
            std::int32_t element_size{};
            std::uintptr_t element_struct{};
            static_cast<void>(walker.memory().Get(inner + walker.layout().property_element_size, element_size));
            static_cast<void>(walker.memory().Get(inner + walker.layout().struct_property_struct, element_struct));
            text << '[';
            const auto count = static_cast<std::uint32_t>(header.count);
            for (std::uint32_t position = 0; position < count && position < rows; ++position) {
                if (position) text << ',';
                const auto address = header.data + static_cast<std::uintptr_t>(position) *
                    static_cast<std::uintptr_t>(element_size > 0 ? element_size : 1);
                if (inner_class == "IntProperty") {
                    std::int32_t value{};
                    if (walker.memory().Get(address, value)) text << value; else text << "null";
                } else if (inner_class == "FloatProperty") {
                    float value{};
                    if (walker.memory().Get(address, value)) emit_real(value); else text << "null";
                } else if (inner_class == "DoubleProperty") {
                    double value{};
                    if (walker.memory().Get(address, value)) emit_real(value); else text << "null";
                } else if (inner_class == "EnumProperty" || inner_class == "ByteProperty") {
                    unsigned char value{};
                    if (walker.memory().Get(address, value)) text << int(value); else text << "null";
                } else if (inner_class == "NameProperty") {
                    hand_collector::NameValue value{};
                    if (walker.memory().Get(address, value)) text << json_quoted(walker.NameBase(value)); else text << "null";
                } else if (inner_class == "StructProperty" && element_struct != 0) {
                    text << '{';
                    bool first_field = true;
                    std::string ignored;
                    walker.ForEachField(element_struct, fields,
                        [&](std::uintptr_t descriptor, const std::string& name, const std::string& type,
                            std::int32_t offset, std::int32_t size, std::uint32_t) {
                            if (!first_field) text << ',';
                            first_field = false;
                            text << json_quoted(name) << ':';
                            write_value(descriptor, address + static_cast<std::uintptr_t>(offset), type, size);
                        }, ignored);
                    text << '}';
                } else {
                    text << "null";
                }
            }
            text << ']';
        };

        const auto emit_struct = [&](const char* field_name, const char* key) {
            hand_collector::Field field;
            std::string ignored;
            if (!walker.FindField(component_class, field_name, field, ignored)) return false;
            if (walker.FieldClass(field.descriptor) != "StructProperty") return false;
            std::uintptr_t structure{};
            if (!walker.memory().Get(field.descriptor + walker.layout().struct_property_struct, structure) || structure == 0)
                return false;
            const auto base = component + static_cast<std::uintptr_t>(field.offset);
            begin(key);
            text << '{';
            bool first_member = true;
            walker.ForEachField(structure, 128,
                [&](std::uintptr_t descriptor, const std::string& name, const std::string& type,
                    std::int32_t offset, std::int32_t size, std::uint32_t) {
                    if (!first_member) text << ',';
                    first_member = false;
                    text << json_quoted(name) << ':';
                    const auto address = base + static_cast<std::uintptr_t>(offset);
                    if (type == "ArrayProperty") emit_array_value(address, descriptor, 64, 32);
                    else write_value(descriptor, address, type, size);
                }, ignored);
            text << '}';
            return true;
        };
        emit_struct("BlindSelectionPreview", "BlindPreview");
        emit_struct("BlindActionState", "BlindActions");
        emit_struct("BossState", "Boss");
        emit_struct("SkipTagState", "SkipTags");
        emit_struct("CurrentBlindRow", "BlindRow");
        emit_struct("LastBlindResult", "LastResult");
        if (playing &&
            !emit_struct("ScorePreview", "ScorePreview") &&
            !emit_struct("SyncedScorePreview", "ScorePreview")) {
            // The UI's preview is distinct from LastBlindResult and from
            // CurrentBlindChips/Mult. Some builds retain it inside a snapshot.
            using PreviewField = std::pair<std::uintptr_t, std::uintptr_t>;
            std::vector<PreviewField> previews;
            std::string diagnostics;
            std::string ignored;
            auto struct_type = [&](std::uintptr_t descriptor) {
                std::uintptr_t type{};
                static_cast<void>(walker.memory().Get(descriptor + walker.layout().struct_property_struct, type));
                return type;
            };
            walker.ForEachField(component_class, 512,
                [&](std::uintptr_t descriptor, const std::string& name, const std::string& type,
                    std::int32_t offset, std::int32_t, std::uint32_t) {
                    if (type != "StructProperty" || offset < 0) return;
                    const auto structure = struct_type(descriptor);
                    if (!structure) return;
                    const auto base = component + static_cast<std::uintptr_t>(offset);
                    const auto label = walker.NameAt(structure + walker.layout().object_name);
                    if (label == "HTBalatroScorePreview") {
                        previews.emplace_back(base, structure);
                    } else if (name.find("Snapshot") != std::string::npos ||
                               label.find("Snapshot") != std::string::npos) {
                        hand_collector::Field field;
                        if (walker.FindField(structure, "ScorePreview", field, ignored) &&
                            walker.FieldClass(field.descriptor) == "StructProperty") {
                            const auto nested = struct_type(field.descriptor);
                            if (nested && walker.NameAt(nested + walker.layout().object_name) == "HTBalatroScorePreview")
                                previews.emplace_back(base + static_cast<std::uintptr_t>(field.offset), nested);
                        }
                    }
                }, ignored);
            bool found = false;
            if (previews.size() == 1) {
                const auto [base, structure] = previews.front();
                std::int32_t score{};
                float chips{}, mult{};
                if (read_scalar(walker, structure, base, "EstimatedScore", score) &&
                    read_scalar(walker, structure, base, "TotalChips", chips) &&
                    read_scalar(walker, structure, base, "TotalMult", mult) &&
                    score >= 0 && std::isfinite(chips) && chips >= 0 && std::isfinite(mult) && mult >= 0) {
                    begin("ScorePreview");
                    text << "{\"EstimatedScore\":" << score << ",\"TotalChips\":";
                    emit_real(chips);
                    text << ",\"TotalMult\":";
                    emit_real(mult);
                    text << '}';
                    found = true;
                }
            }
            // Some builds expose the preview through a getter only. Invoke it
            // only when reflection confirms a single, plain-data return slot.
            const auto fn = find_function(component_class, "GetScorePreview");
            hand_collector::Field returned, estimate;
            std::string why;
            std::uintptr_t structure{};
            std::uint16_t size{};
            if (!found && fn && walker.FindField(fn, "ReturnValue", returned, why) &&
                walker.FieldClass(returned.descriptor) == "StructProperty" &&
                walker.memory().Get(returned.descriptor + walker.layout().struct_property_struct, structure) &&
                walker.FindField(structure, "EstimatedScore", estimate, why) &&
                walker.FieldClass(estimate.descriptor) == "IntProperty" &&
                estimate.element_size == sizeof(std::int32_t) &&
                estimate.offset <= returned.element_size - estimate.element_size &&
                walker.memory().Get(fn + walker.layout().function_parms_size, size) &&
                returned.offset == 0 && returned.element_size == size) {
                unsigned parameters = 0;
                bool plain = true;
                const bool signature = walker.ForEachField(fn, 8,
                    [&](std::uintptr_t, const std::string&, const std::string&,
                        std::int32_t, std::int32_t, std::uint32_t) { ++parameters; }, why);
                const bool shape = walker.ForEachField(structure, 64,
                    [&](std::uintptr_t, const std::string&, const std::string& type,
                        std::int32_t, std::int32_t, std::uint32_t) {
                        plain &= (type == "IntProperty" || type == "FloatProperty" ||
                                  type == "DoubleProperty" || type == "BoolProperty" ||
                                  type == "ByteProperty" || type == "NameProperty");
                    }, why);
                std::vector<unsigned char> buffer;
                if (signature && parameters == 1 && shape && plain &&
                    call_no_args(index, serial, "GetScorePreview", buffer, why, {}, size)) {
                    std::int32_t score{};
                    std::memcpy(&score, buffer.data() + estimate.offset, sizeof(score));
                    begin("ScorePreview");
                    text << "{\"EstimatedScore\":" << score << '}';
                    found = true;
                }
                if (!found && shape && !plain) why = "getter_return_has_engine_owned_members";
            }
            if (!found) {
                begin("score_preview_probe");
                text << "{\"typed_component_fields\":" << previews.size()
                     << ",\"getter\":" << (fn ? "true" : "false")
                     << ",\"getter_detail\":" << json_quoted(why) << ",\"parameters\":[";
                bool first_parameter = true;
                walker.ForEachField(fn, 8,
                    [&](std::uintptr_t, const std::string& name, const std::string& type,
                        std::int32_t, std::int32_t, std::uint32_t) {
                        if (!first_parameter) text << ',';
                        first_parameter = false;
                        text << json_quoted(name + ":" + type);
                    }, diagnostics);
                text << "]}";
            }
        }
        emit_struct("BalatroRandom", "BalatroRandom");
        // The shelf card's CardID is an FName; publish its raw index so a
        // purchase request can reuse the exact value the engine holds.
        {
            ArrayShape shelf;
            if (array_shape(walker, component_class, "ShopCards", shelf)) {
                hand_collector::Field card_field;
                std::string ignored;
                hand_collector::ArrayHeader header;
                std::string why;
                if (walker.FindField(shelf.element, "CardID", card_field, ignored) &&
                    walker.ReadArray(component, shelf.field.offset, header, why)) {
                    begin("ShopCardIds");
                    text << '[';
                    for (std::uint32_t position = 0;
                         position < static_cast<std::uint32_t>(header.count) && position < 32; ++position) {
                        const auto element = header.data + static_cast<std::uintptr_t>(position) *
                            static_cast<std::uintptr_t>(shelf.size);
                        hand_collector::NameValue name{};
                        if (!walker.memory().Get(element + static_cast<std::uintptr_t>(card_field.offset), name))
                            continue;
                        if (position) text << ',';
                        text << "{\"index\":" << position << ",\"name_id\":" << name.id
                             << ",\"number\":" << name.number << '}';
                    }
                    text << ']';
                }
            }
        }

        // Full per-element decode of the three identity lists: every field the
        // element struct exports, including nested arrays such as AttachEffects
        // and the permanent bonus values. The curated rows above keep carrying
        // only the identity a request needs.
        for (const auto* name : {"HandCards", "GridBuildings", "Jokers", "DrawPile", "DiscardPile", "PlayedPile", "PermanentDeck", "ShopCards"}) {
            if (std::strcmp(name, "ShopCards") == 0 && !shopping) continue;
            hand_collector::Field detail_field;
            std::string detail_ignored;
            if (!walker.FindField(component_class, name, detail_field, detail_ignored)) continue;
            if (walker.FieldClass(detail_field.descriptor) != "ArrayProperty") continue;
            const std::string detail_key = std::string(name) + "Detail";
            const bool full_list = std::strcmp(name, "Jokers") == 0 || std::strcmp(name, "DrawPile") == 0 ||
                                   std::strcmp(name, "PermanentDeck") == 0;
            begin(detail_key.c_str());
            emit_array_value(component + static_cast<std::uintptr_t>(detail_field.offset),
                             detail_field.descriptor, full_list ? kMaximumSnapshotArrayCount : 24,
                             full_list ? 64 : 40);
        }
        // Component containers that are not part of the curated views above.
        // Rows are decoded by element type, so a coupon list, a plot candidate
        // list and a settlement step list all come out without a per-field
        // table; the counts stay for a quick equality check on a side effect.
        {
            std::ostringstream counts;
            bool first_count = true;
            for (const auto* name : {"Jokers", "DrawPile", "PermanentDeck", "OwnedCoupons", "ShopPackOffers", "RegularShopCouponIDs",
                                     "BossEffectHistory", "SyncedPlotPurchaseCosts", "ShopPlotCandidates",
                                     "PendingPackChoices", "PendingPackCards",
                                     "PreparedThemePacks", "SyncedPhantomPackBuildings"}) {
                hand_collector::Field field;
                std::string ignored;
                if (!walker.FindField(component_class, name, field, ignored)) continue;
                if (walker.FieldClass(field.descriptor) != "ArrayProperty") continue;
                std::int32_t count{};
                if (!walker.memory().Get(component + static_cast<std::uintptr_t>(field.offset) + 8, count)) continue;
                if (!first_count) counts << ',';
                first_count = false;
                counts << json_quoted(name) << ':' << count;
                if (std::strcmp(name, "Jokers") == 0 || std::strcmp(name, "DrawPile") == 0 ||
                    std::strcmp(name, "PermanentDeck") == 0) continue;  // Already published above.
                begin(name);
                emit_array_value(component + static_cast<std::uintptr_t>(field.offset), field.descriptor, 64, 32);
            }
            if (!first_count) {
                begin("array_counts");
                text << '{' << counts.str() << '}';
            }
        }
        text << '}';
        return text.str();
    }

    std::string artifact(const std::string& ticket, const hand_collector::Hand& hand,
                         std::uint32_t index, std::uint32_t serial, std::string_view state) const {
        std::ostringstream text;
        text << "{\"source\":\"research.balatro-hand\",\"ticket\":" << json_quoted(ticket)
             << ",\"op\":\"hand_read\",\"status\":" << json_quoted(hand.reason)
             << ",\"read_state\":" << json_quoted(hand.state)
             << ",\"at_ms\":" << utc_ms()
             << ",\"host\":" << json_quoted(session.filename().string())
             << ",\"game_thread\":" << (thread_verified ? "true" : "false")
             << ",\"thread_source\":" << json_quoted(thread_verified ? "framework" : "host_game_update")
             << ",\"read_method\":\"reflection_property\",\"property_read\":true,\"getter_called\":false"
             << ",\"candidate_index\":" << index << ",\"candidate_serial\":" << serial;
        if (const auto value = tick()) text << ",\"game_tick\":" << *value;
        text << ",\"gobjects\":" << json_quoted(hex(registry.base))
             << ",\"object_count\":" << registry.count;
        if (hand.hand_offset) {
            text << ",\"hand_property\":{\"name\":\"HandCards\",\"offset\":" << *hand.hand_offset;
            if (hand.element_size) text << ",\"element_size\":" << *hand.element_size;
            if (hand.card_offset) text << ",\"card_offset\":" << *hand.card_offset;
            if (hand.guid_offset) text << ",\"guid_offset\":" << *hand.guid_offset;
            text << ",\"fields\":[";
            for (std::size_t position = 0; position < hand.fields_read.size(); ++position) {
                if (position) text << ',';
                text << json_quoted(hand.fields_read[position]);
            }
            text << "]}";
        }
        if (hand.state == "success" || hand.state == "empty") {
            text << ",\"hand\":[";
            for (std::size_t position = 0; position < hand.cards.size(); ++position) {
                const auto& card = hand.cards[position];
                if (position) text << ',';
                text << "{\"id\":" << json_quoted(card.instance_id)
                     << ",\"id_payload\":" << json_quoted(card.instance_payload)
                     << ",\"card\":" << json_quoted(card.card_id)
                     << ",\"array_index\":" << card.array_index;
                // Absent attributes stay absent: this reader never invents a
                // zero or a false for a field it did not export.
                if (card.selected) text << ",\"bIsSelected\":" << (*card.selected ? "true" : "false");
                if (card.shop_final_price) text << ",\"ShopFinalPrice\":" << *card.shop_final_price;
                if (card.upgrade_level) text << ",\"UpgradeLevel\":" << *card.upgrade_level;
                text << '}';
            }
            text << ']';
        }
        if (!state.empty()) text << ",\"state\":" << state;
        text << "}\n";
        return text.str();
    }

    static const char* action_function(std::string_view op) {
        if (op == "settle") return "RequestManualSettlement";
        if (op == "finish") return "RequestFinishCurrentBlind";
        if (op == "skip") return "RequestSkipCurrentBlind";
        if (op == "start") return "RequestStartCurrentBlind";
        if (op == "skip_shop") return "RequestSkipShop";
        if (op == "play_all") return "RequestPlayAllHandCards";
        return nullptr;
    }

    // Remember the component across a plugin reload. The object lives in the
    // same game process, so its index/serial stay valid; the class name is
    // re-checked before the value is trusted.
    // Locate the component by walking the object array. Every process needs
    // this once: without it the plugin can only learn the component from a
    // successful hand read, which leaves a fresh process unable to answer even
    // a revision query. A hit is remembered in component.txt.
    bool scan_for_component() {
        if (!ensure_registry()) return false;
        auto walker = this->walker();
        const auto& layout = walker.layout();
        if (registry.items == 0 || registry.count == 0) return false;
        const std::int64_t started = utc_ms();
        std::uint32_t found{};
        std::uint32_t found_serial{};
        for (std::uint32_t index = 0; index < registry.count; ++index) {
            std::uintptr_t chunk{};
            const auto page = index / registry.chunk_size;
            if (!walker.memory().Get(registry.items + static_cast<std::uintptr_t>(page) * sizeof(std::uintptr_t),
                                     chunk) || chunk == 0) {
                continue;
            }
            const auto slot = chunk +
                static_cast<std::uintptr_t>(index % registry.chunk_size) * layout.item_stride;
            std::uintptr_t object{};
            std::uint32_t serial{};
            if (!walker.memory().Get(slot + layout.item_object, object) || object == 0) continue;
            if (!walker.memory().Get(slot + layout.item_serial, serial)) continue;
            std::uintptr_t klass{};
            if (!walker.memory().Get(object + layout.object_class, klass) || klass == 0) continue;
            hand_collector::NameValue name{};
            if (!walker.memory().Get(klass + layout.object_name, name)) continue;
            if (walker.NameBase(name) != "HTBalatroLikeComponent") continue;
            const auto object_name = walker.NameAt(object + layout.object_name);
            if (serial == 0 || object_name.empty() || object_name.starts_with("Default__")) continue;
            if (found != 0) {
                trace("component scan found multiple instances");
                return false;
            }
            found = index;
            found_serial = serial;
        }
        if (found == 0) {
            trace("component scan found nothing");
            return false;
        }
        trace("component scan hit index=" + std::to_string(found) + " serial=" +
              std::to_string(found_serial) + " in " + std::to_string(utc_ms() - started) + "ms");
        candidate_index = found;
        candidate_serial = found_serial;
        remember_component(found, found_serial);
        return true;
    }

    bool restore_component() {
        if (candidate_index != 0 && candidate_serial != 0) return true;
        std::ifstream in(directory / L"component.txt");
        unsigned long index{};
        unsigned long serial{};
        if (!(in >> index >> serial) || index == 0 || serial == 0) return scan_for_component();
        if (index >= hand_collector::kMaximumObjects) return scan_for_component();
        auto walker = this->walker();
        std::uintptr_t object{};
        std::string why;
        if (!walker.Object(registry, static_cast<std::uint32_t>(index),
                           static_cast<std::uint32_t>(serial), object, why)) {
            return false;
        }
        if (walker.NameAt(object + walker.layout().object_name).starts_with("Default__")) return false;
        std::uintptr_t component_class{};
        if (!walker.memory().Get(object + walker.layout().object_class, component_class) || component_class == 0)
            return false;
        if (walker.NameAt(component_class + walker.layout().object_name) != "HTBalatroLikeComponent") return false;
        candidate_index = static_cast<std::uint32_t>(index);
        candidate_serial = static_cast<std::uint32_t>(serial);
        return true;
    }

    void remember_component(std::uint32_t index, std::uint32_t serial) {
        std::ofstream out(directory / L"component.txt", std::ios::trunc);
        if (out) out << index << ' ' << serial << '\n';
    }

    std::int64_t current_revision() {
        if (!ensure_registry()) return -1;
        if (!restore_component()) return -1;
        std::vector<unsigned char> buffer;
        std::string why;
        if (!call_no_args(candidate_index, candidate_serial, "GetSnapshotRevision", buffer, why) ||
            buffer.size() < 8) {
            return -1;
        }
        std::int64_t revision{};
        std::memcpy(&revision, buffer.data(), sizeof(revision));
        return revision;
    }

    void publish_action(const std::string& status) {
        std::ostringstream text;
        text << "{\"source\":\"research.balatro-hand\",\"ticket\":" << json_quoted(action.ticket)
             << ",\"op\":" << json_quoted(action.op)
             << ",\"status\":" << json_quoted(status)
             << ",\"before_revision\":" << action.before
             << ",\"arguments\":[";
        for (std::size_t index = 0; index < action.arguments.size(); ++index) {
            if (index) text << ',';
            text << json_quoted(action.arguments[index]);
        }
        const bool discovery = action.op == "find_component";
        text << ']' << ",\"after_revision\":" << (discovery ? -1 : current_revision())
             << ",\"at_ms\":" << utc_ms()
             << ",\"host\":" << json_quoted(session.filename().string()) << "}\n";
        std::string token = status;
        std::string document = text.str();
        if (!json_balanced(document)) {
            document = "{\"source\":\"research.balatro-hand\",\"status\":\"internal_json_error\"}\n";
            token = "internal_json_error";
        }
        if (!publish(directory / (action.ticket + ".action.json"), document)) return;
        if (!discovery) publish(directory / (action.ticket + ".action.status"), token);
    }

    void poll_action() {
        if(action.op=="citypaver_traffic" && traffic_call.id) {
            std::string status;
            {
                std::lock_guard lock(traffic_mutex);
                const auto it=traffic_results.find({traffic_call.id,traffic_call.generation});
                if(it!=traffic_results.end())status=it->second;
            }
            if(status.empty() && std::chrono::steady_clock::now()<action.deadline)return;
            if(status.empty()){
                if(ipc->cancel)ipc->cancel(ipc->user,traffic_call);
                status="traffic_delivery_uncertain";
            }
            traffic_call={};
            publish_action(status);action={};
            return;
        }
        if (action.pack_take) {
            AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
            const auto now = std::chrono::steady_clock::now();
            const auto request_scan = [&] {
                if (ui == nullptr || ui->request_scan == nullptr) return;
                if (now - action.pack_scan < 900ms) return;
                action.pack_scan = now;
                AnomalyGenerationHandleV1 request{};
                static_cast<void>(ui->request_scan(ui->user, &request));
            };
            if (action.pack_step == 0 && find_clickable("OpenPack", 0, button)) {
                if (click_button(button)) {
                    trace("pack_take opened");
                    action.pack_step = 1;
                    action.pack_scan = {};
                    action.deadline = std::chrono::steady_clock::now() + 6000ms;
                }
            } else if (action.pack_step == 1 &&
                       (find_clickable("PackChoiceItem", action.pack_choice, button) ||
                        find_clickable("PhantomCandidateItem", action.pack_choice, button))) {
                if (click_button(button)) {
                    trace("pack_take picked " + std::to_string(action.pack_choice) + " (" +
                          std::string(button.name) + ")");
                    action.pack_step = 2;
                    action.pack_scan = {};
                    action.deadline = std::chrono::steady_clock::now() + 8000ms;
                }
            } else if (action.pack_step == 2 && find_any("Confirm", 0, button)) {
                if (click_forced(button)) {
                    trace("pack_take confirmed");
                    publish_action("pack_done");
                    action = {};
                    return;
                }
            }
            request_scan();
            if (std::chrono::steady_clock::now() < action.deadline) return;
            trace("pack_take timed out at step " + std::to_string(action.pack_step));
            publish_action("pack_timeout");
            action = {};
            return;
        }
        if (action.rescan_retry) {
            if (ui == nullptr) {
                ui = anomaly::sdk::Host(host)
                    .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
            }
            AnomalyNteUiButtonsStatusV1 status{sizeof(status)};
            if (ui != nullptr && ui->status != nullptr && ui->status(ui->user, &status).code == 0 &&
                status.button_count != 0 && status.catalog_sequence != action.rescan_before) {
                std::string why;
                if (dump_controls(why)) {
                    trace("rescan refreshed catalog");
                    publish_action("dump_ready");
                    action = {};
                    return;
                }
            }
            if (std::chrono::steady_clock::now() < action.deadline) return;
            trace("rescan expired");
            publish_action("scan_timeout");
            action = {};
            return;
        }
        if (action.click_retry) {
            std::string why;
            for (const auto& needle : action.arguments) {
                const char* outcome = click_text(needle, why);
                if (outcome != nullptr) {
                    trace("click matched after scan");
                    publish_action(outcome);
                    action = {};
                    return;
                }
                if (why == "scan_requested") break;
            }
            if (std::chrono::steady_clock::now() < action.deadline) return;
            trace("click retry expired");
            publish_action(why.empty() ? "control_not_found" : why.c_str());
            action = {};
            return;
        }
        const auto revision = current_revision();
        if (revision >= 0 && revision != action.before) {
            publish_action("confirmed");
            action = {};
            return;
        }
        if (std::chrono::steady_clock::now() < action.deadline) return;
        publish_action(revision >= 0 ? "submitted" : "uncertain");
        action = {};
    }

    // "0123456789abcdef..." -> the 16 bytes the engine stores. The text form is
    // FGuid::ToString(Digits), so each word reads big-endian while memory is
    // little-endian.
    static bool parse_guid(const std::string& text, unsigned char* out) {
        if (text.size() != 32) return false;
        for (const char character : text) {
            const bool digit = character >= '0' && character <= '9';
            const bool lower = character >= 'a' && character <= 'f';
            const bool upper = character >= 'A' && character <= 'F';
            if (!digit && !lower && !upper) return false;
        }
        for (int word = 0; word < 4; ++word) {
            for (int byte = 0; byte < 4; ++byte) {
                const auto pair = text.substr(static_cast<std::size_t>((word * 4 + byte) * 2), 2);
                out[word * 4 + (3 - byte)] = static_cast<unsigned char>(std::stoi(pair, nullptr, 16));
            }
        }
        return true;
    }

    // TArray header: data pointer, count, capacity. The storage stays alive in
    // the caller's frame until the engine call returns.
    static void write_array_header(std::vector<unsigned char>& buffer, std::size_t offset,
                                   const void* data, std::int32_t count) {
        const auto pointer = reinterpret_cast<std::uintptr_t>(data);
        std::memcpy(buffer.data() + offset, &pointer, sizeof(pointer));
        std::memcpy(buffer.data() + offset + 8, &count, sizeof(count));
        std::memcpy(buffer.data() + offset + 12, &count, sizeof(count));
    }

    void trace(const std::string& line) {
        std::ofstream out(directory / L"action.log", std::ios::app);
        if (out) out << utc_ms() << ' ' << line << '\n';
    }

    // The caller states the revision its decision was made on; a mismatch is
    // rejected instead of applied to a state the decision never saw.
    bool claim_action() {
        std::error_code error;
        fs::create_directories(directory, error);
        // One file per ticket. A retry then writes its own request instead of
        // overwriting the one the collector is executing, which used to lose a
        // ticket and leave the trainer waiting for a receipt that never came.
        fs::path inbox;
        for (const auto& entry : fs::directory_iterator(directory, error)) {
            const auto name = entry.path().filename().wstring();
            if (name.rfind(L"action.request.", 0) != 0) continue;
            if (inbox.empty() || entry.path().filename() < inbox.filename()) inbox = entry.path();
        }
        if (inbox.empty()) {
            auto legacy = directory / L"action.request";
            if (!fs::exists(legacy, error)) return false;
            inbox = legacy;
        }
        auto claimed = directory / L"action.claimed";
        // Only clear a claimed file whose ticket already has a receipt: the
        // 10 second rule deleted requests that were still being processed.
        if (fs::exists(claimed, error)) {
            std::string stale;
            {
                std::ifstream previous(claimed);
                previous >> stale;
            }
            const auto receipt = directory / fs::path(stale + ".action.json");
            if (stale.empty() || fs::exists(receipt, error)) {
                trace("dropped answered claimed ticket=" + stale);
                fs::remove(claimed, error);
            }
        }
        if (!MoveFileExW(inbox.c_str(), claimed.c_str(), MOVEFILE_REPLACE_EXISTING)) return false;
        std::ifstream in(claimed);
        std::string ticket;
        std::string op;
        std::string token;
        std::int64_t expected{};
        std::vector<std::string> arguments;
        const bool header_ok = static_cast<bool>(in >> ticket >> op >> expected);
        while (in >> token) arguments.push_back(token);
        fs::remove(claimed, error);
        trace("claimed bytes=" + std::to_string(ticket.size()) + " op=" + op);
        if (!header_ok || ticket.size() != 32 ||
            ticket.find_first_not_of("0123456789abcdef") != std::string::npos) {
            trace("malformed header");
            action = {};
            action.ticket = "malformed";
            action.op = op.empty() ? "unknown" : op;
            publish_action("malformed_request");
            action = {};
            return true;
        }

        action = {};
        action.ticket = ticket;
        action.op = op;
        action.arguments = arguments;
        const auto fail = [this](const char* status) {
            trace(std::string("fail ") + status);
            publish_action(status);
            action = {};
        };

        if (op == "find_component" && expected == -1 && arguments.empty()) {
            candidate_index = 0;
            candidate_serial = 0;
            publish_action(scan_for_component() ? "component_ready" : "component_unavailable");
            action = {};
            return true;
        }

        const auto revision = current_revision();
        if (revision < 0) { fail("revision_unavailable"); return true; }
        action.before = revision;
        if (revision != expected) { fail("revision_mismatch"); return true; }

        if(op=="citypaver_traffic") {
            city_traffic::Request req{revision};
            if(arguments.size()!=2 || arguments[0]==arguments[1] ||
               !parse_guid(arguments[0],reinterpret_cast<unsigned char*>(req.card.data())) ||
               !parse_guid(arguments[1],reinterpret_cast<unsigned char*>(req.building.data()))) {
                fail("invalid_instance_id");return true;
            }
            if(!ipc || !ipc->invoke_async){fail("traffic_provider_missing");return true;}
            if(!is_game_thread()){fail("traffic_unavailable");return true;}
            auto selector=city_traffic::selector();
            {std::lock_guard lock(traffic_mutex);traffic_results.clear();}
            const auto status=ipc->invoke_async(ipc->user,&selector,
                {reinterpret_cast<const uint8_t*>(&req),sizeof(req)},
                traffic_complete,this,&traffic_call);
            if(status.code) {
                traffic_call={};
                fail(status.reserved==ANOMALY_IPC_ERROR_V1_PROVIDER_MISSING ?
                     "traffic_provider_missing":"traffic_queue_rejected");
            } else {
                action.active=true;
                action.deadline=std::chrono::steady_clock::now()+4s;
            }
            return true;
        }
        std::vector<unsigned char> identifiers;   // GUID array storage
        std::function<void(std::vector<unsigned char>&)> fill;
        const char* function = nullptr;
        bool immediate = false;
        if (op == "discard" || op == "play") {
            if (arguments.empty() || arguments.size() > 16) { fail("missing_arguments"); return true; }
            identifiers.resize(arguments.size() * 16);
            for (std::size_t index = 0; index < arguments.size(); ++index) {
                if (!parse_guid(arguments[index], identifiers.data() + index * 16)) {
                    fail("invalid_instance_id");
                    return true;
                }
            }
            function = op == "discard" ? "RequestDiscardHandCardsByID" : "RequestPlaySelectedCardsByID";
            fill = [&identifiers](std::vector<unsigned char>& buffer) {
                write_array_header(buffer, 0, identifiers.data(),
                                   static_cast<std::int32_t>(identifiers.size() / 16));
            };
        } else if (op == "place") {
            if (arguments.size() != 4) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{};
            unsigned char instance[16]{};
            if (!parse_guid(ticket, request_id) || !parse_guid(arguments[0], instance)) {
                fail("invalid_instance_id");
                return true;
            }
            std::int32_t grid_x{};
            std::int32_t grid_y{};
            int rotated{};
            try {
                grid_x = std::stoi(arguments[1]);
                grid_y = std::stoi(arguments[2]);
                rotated = std::stoi(arguments[3]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            function = "RequestPlaceBuildingWithRequestID";
            fill = [request_id, instance, grid_x, grid_y, rotated](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data() + 0, request_id, 16);
                std::memcpy(buffer.data() + 16, instance, 16);
                std::memcpy(buffer.data() + 32, &grid_x, sizeof(grid_x));
                std::memcpy(buffer.data() + 36, &grid_y, sizeof(grid_y));
                buffer[40] = rotated ? 1 : 0;
            };
        } else if (op == "select" || op == "deselect") {
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            unsigned char instance[16]{};
            if (!parse_guid(arguments[0], instance)) { fail("invalid_instance_id"); return true; }
            const bool selected = op == "select";
            function = "RequestSetCardSelectedByID";
            immediate = true;
            fill = [instance, selected](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data() + 0, instance, 16);
                buffer[16] = selected ? 1 : 0;
            };
        } else if (op == "move_joker") {
            if (arguments.size() < 5 || arguments.size() > 67 ||
                (arguments[2] != "0" && arguments[2] != "1") || arguments[0] == arguments[1]) {
                fail("invalid_arguments");
                return true;
            }
            unsigned char request[16]{}, moving[16]{}, target[16]{};
            if (!parse_guid(ticket, request) || !parse_guid(arguments[0], moving) || !parse_guid(arguments[1], target)) {
                fail("invalid_instance_id");
                return true;
            }
            identifiers.resize((arguments.size() - 3) * 16);
            std::vector<std::string> order;
            for (std::size_t i = 3; i < arguments.size(); ++i) {
                if (!parse_guid(arguments[i], identifiers.data() + (i - 3) * 16) ||
                    std::find(order.begin(), order.end(), arguments[i]) != order.end()) {
                    fail("invalid_rack_order");
                    return true;
                }
                order.push_back(arguments[i]);
            }
            if (std::find(order.begin(), order.end(), arguments[0]) == order.end() ||
                std::find(order.begin(), order.end(), arguments[1]) == order.end()) {
                fail("invalid_rack_order");
                return true;
            }
            std::vector<unsigned char> legal;
            std::string why;
            if (!call_no_args(candidate_index, candidate_serial, "CanReorderJokers", legal, why, {}, 1) ||
                legal.empty() || !legal[0]) {
                fail("reorder_blocked");
                return true;
            }
            const auto after = arguments[2] == "1";
            function = "RequestMoveJokerWithRequestID";
            // The engine copies this expected GUID order during the request.
            fill = [request, moving, target, after, &identifiers](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), request, 16);
                std::memcpy(buffer.data() + 16, moving, 16);
                std::memcpy(buffer.data() + 32, target, 16);
                buffer[48] = after ? 1 : 0;
                write_array_header(buffer, 56, identifiers.data(), static_cast<std::int32_t>(identifiers.size() / 16));
            };
        } else if (op == "sell_joker") {
            if (arguments.size() != 2) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{}, instance[16]{};
            if (!parse_guid(ticket, request_id) || !parse_guid(arguments[0], instance)) {
                fail("invalid_instance_id"); return true;
            }
            bool allowed{};
            std::int32_t price{-1};
            std::string why;
            if (!joker_sale_quote(candidate_index, candidate_serial, instance, allowed, price, why)) {
                fail(why.empty() ? "sale_quote_unavailable" : why.c_str()); return true;
            }
            if (!allowed) { fail("sale_not_allowed"); return true; }
            if (std::to_string(price) != arguments[1]) { fail("sale_price_changed"); return true; }
            function = "RequestSellJokerByID";
            fill = [request_id, instance, price](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), request_id, 16);
                std::memcpy(buffer.data() + 16, instance, 16);
                std::memcpy(buffer.data() + 32, &price, sizeof(price));
            };
        } else if (op == "buy_card") {
            // buy_card <instance guid> <card id> <expected price>
            if (arguments.size() != 4) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{};
            unsigned char instance[16]{};
            if (!parse_guid(ticket, request_id) || !parse_guid(arguments[0], instance)) {
                fail("invalid_instance_id");
                return true;
            }
            std::uint32_t card_name{};
            std::uint32_t number{};
            std::int32_t price{};
            try {
                card_name = static_cast<std::uint32_t>(std::stoul(arguments[1]));
                number = static_cast<std::uint32_t>(std::stoul(arguments[2]));
                price = std::stoi(arguments[3]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            if (card_name == 0) { fail("name_unresolved"); return true; }
            function = "RequestBuyShopCardByID";
            fill = [request_id, instance, card_name, number, price](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data() + 0, request_id, 16);
                std::memcpy(buffer.data() + 16, instance, 16);
                std::memcpy(buffer.data() + 32, &card_name, sizeof(card_name));
                std::memcpy(buffer.data() + 36, &number, sizeof(number));
                std::memcpy(buffer.data() + 40, &price, sizeof(price));
            };
        } else if (op == "buy_slot") {
            // The shelf-position form: no identity, no expected values. It is
            // the same call a click on the shelf slot makes, so it works when
            // the name-keyed form cannot be prepared.
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            int slot{};
            try {
                slot = std::stoi(arguments[0]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            function = "RequestBuyShopCard";
            fill = [slot](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), &slot, sizeof(slot));
            };
        } else if (op == "swap_buildings") {
            // swap_buildings <id1> <x1> <y1> <id2> <x2> <y2> <spare x> <spare y>
            //
            // The component has no swap RPC: moving onto an occupied cell is
            // accepted but changes nothing. A swap therefore needs a FREE cell
            // as a temporary spot and costs three moves. The caller supplies
            // both positions because it already read them.
            if (arguments.size() != 8) { fail("missing_arguments"); return true; }
            unsigned char first[16]{};
            unsigned char second[16]{};
            if (!parse_guid(arguments[0], first) || !parse_guid(arguments[3], second)) {
                fail("invalid_instance_id");
                return true;
            }
            int values[6]{};
            const std::size_t source[6] = {1, 2, 4, 5, 6, 7};
            for (int index = 0; index < 6; ++index) {
                try {
                    values[index] = std::stoi(arguments[source[index]]);
                } catch (...) {
                    fail("invalid_arguments");
                    return true;
                }
            }
            const struct Step { const unsigned char* id; int x; int y; } steps[3] = {
                {first, values[4], values[5]},
                {second, values[0], values[1]},
                {first, values[2], values[3]},
            };
            trace("swap_buildings three moves");
            std::vector<unsigned char> buffer;
            std::string why;
            for (int index = 0; index < 3; ++index) {
                unsigned char instance[16]{};
                std::memcpy(instance, steps[index].id, 16);
                const int x = steps[index].x;
                const int y = steps[index].y;
                const auto fill = [instance, x, y](std::vector<unsigned char>& target) {
                    std::memcpy(target.data(), instance, 16);
                    std::memcpy(target.data() + 16, &x, sizeof(x));
                    std::memcpy(target.data() + 20, &y, sizeof(y));
                };
                if (!call_no_args(candidate_index, candidate_serial, "RequestMoveBuildingByID",
                                  buffer, why, fill)) {
                    // The board is half-moved now, so report which step stopped
                    // and let the caller re-read instead of assuming no change.
                    trace("swap step " + std::to_string(index) + " failed: " + why);
                    fail(("swap_partial_" + std::to_string(index) + "_" + why).c_str());
                    return true;
                }
            }
            publish_action("confirmed");
            action = {};
            return true;
        } else if (op == "select_theme") {
            // select_theme <pack guid> <choice guid>
            // RequestSelectThemePackByID: Guid request(16) + Guid pack(16) +
            // Guid choice(16) = 48 bytes. The choices come from
            // PendingPackChoices (ChoiceID + content name per element).
            if (arguments.size() != 2) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{};
            unsigned char pack[16]{};
            unsigned char choice[16]{};
            if (!parse_guid(ticket, request_id) || !parse_guid(arguments[0], pack) ||
                !parse_guid(arguments[1], choice)) {
                fail("invalid_arguments");
                return true;
            }
            function = "RequestSelectThemePackByID";
            fill = [request_id, pack, choice](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data() + 0, request_id, 16);
                std::memcpy(buffer.data() + 16, pack, 16);
                std::memcpy(buffer.data() + 32, choice, 16);
            };
        } else if (op == "jokers_progress") {
            // jokers_progress <instance guid>... — one round trip for the whole
            // joker row. GetJokerProgress returns a 76-byte structure whose
            // float at +52 is the additive value, +56 the multiplier and whose
            // int at +60 is the running counter (verified on WelcomeBack 1.2
            // and Ramen 1.54).
            if (arguments.empty()) { fail("missing_arguments"); return true; }
            if (arguments.size() > 12) { fail("too_many_jokers"); return true; }
            std::ostringstream dump;
            dump << "{\"jokers\":[";
            bool first_entry = true;
            for (const auto& argument : arguments) {
                unsigned char instance[16]{};
                if (!parse_guid(argument, instance)) { fail("invalid_instance_id"); return true; }
                std::vector<unsigned char> buffer;
                std::string why;
                const auto fill = [instance](std::vector<unsigned char>& target) {
                    std::memcpy(target.data(), instance, 16);
                };
                if (!call_no_args(candidate_index, candidate_serial, "GetJokerProgress",
                                  buffer, why, fill)) {
                    fail(why.empty() ? "invoke_failed" : why.c_str());
                    return true;
                }
                float value{};
                float mult{};
                std::int32_t counter{};
                if (buffer.size() >= 16 + 64) {
                    std::memcpy(&value, buffer.data() + 16 + 52, 4);
                    std::memcpy(&mult, buffer.data() + 16 + 56, 4);
                    std::memcpy(&counter, buffer.data() + 16 + 60, 4);
                }
                if (!first_entry) dump << ',';
                first_entry = false;
                dump << "{\"id\":" << json_quoted(argument) << ",\"value\":";
                dump << value;
                dump << ",\"mult\":";
                dump << mult;
                dump << ",\"counter\":" << counter << '}';
            }
            dump << "]}\n";
            publish(directory / (ticket + ".jokers.json"), dump.str());
            publish_action("jokers_dumped");
            action = {};
            return true;
        } else if (op == "joker_progress") {
            // joker_progress <instance guid> — dump GetJokerProgress's 76-byte
            // return structure as raw int32 words so a known on-screen value can
            // be matched to an offset.
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            unsigned char instance[16]{};
            if (!parse_guid(arguments[0], instance)) { fail("invalid_instance_id"); return true; }
            std::vector<unsigned char> buffer;
            std::string why;
            const auto fill = [instance](std::vector<unsigned char>& target) {
                std::memcpy(target.data(), instance, 16);
            };
            if (!call_no_args(candidate_index, candidate_serial, "GetJokerProgress",
                              buffer, why, fill)) {
                fail(why.empty() ? "invoke_failed" : why.c_str());
                return true;
            }
            std::ostringstream dump;
            dump << "{\"ticket\":" << json_quoted(ticket) << ",\"words\":[";
            const auto words = (buffer.size() > 16 ? (buffer.size() - 16) / 4 : 0);
            for (std::size_t index = 0; index < words; ++index) {
                std::int32_t word{};
                std::memcpy(&word, buffer.data() + 16 + index * 4, 4);
                if (index) dump << ',';
                dump << word;
            }
            dump << "],\"float_words\":[";
            for (std::size_t index = 0; index < words; ++index) {
                float value{};
                std::memcpy(&value, buffer.data() + 16 + index * 4, 4);
                if (index) dump << ',';
                dump << value;
            }
            dump << "]}\n";
            publish(directory / (ticket + ".joker.json"), dump.str());
            publish_action("joker_dumped");
            action = {};
            return true;
        } else if (op == "buy_plot") {
            // buy_plot <x> <y> <type> <cost> <board>
            // PlotPurchaseRequest: Guid request(16) + Cell(8) + type(4) + cost(4)
            // + board(4) + expected_cell(4) = 40 bytes.
            if (arguments.size() != 5) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{};
            if (!parse_guid(ticket, request_id)) { fail("invalid_request_id"); return true; }
            int values[5]{};
            for (int index = 0; index < 5; ++index) {
                try {
                    values[index] = std::stoi(arguments[index]);
                } catch (...) {
                    fail("invalid_arguments");
                    return true;
                }
            }
            function = "RequestConfirmPlotPurchase";
            fill = [request_id, values](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), request_id, 16);
                std::memcpy(buffer.data() + 16, &values[0], 4);   // x
                std::memcpy(buffer.data() + 20, &values[1], 4);   // y
                std::memcpy(buffer.data() + 24, &values[2], 4);   // type
                std::memcpy(buffer.data() + 28, &values[3], 4);   // cost
                std::memcpy(buffer.data() + 32, &values[4], 4);   // board
                const std::int32_t expected_cell = 0;
                std::memcpy(buffer.data() + 36, &expected_cell, 4);
            };
        } else if (op == "move_building") {
            // move_building <instance guid> <x> <y>
            if (arguments.size() != 3) { fail("missing_arguments"); return true; }
            unsigned char instance[16]{};
            if (!parse_guid(arguments[0], instance)) { fail("invalid_instance_id"); return true; }
            std::int32_t x{};
            std::int32_t y{};
            try {
                x = std::stoi(arguments[1]);
                y = std::stoi(arguments[2]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            function = "RequestMoveBuildingByID";
            fill = [instance, x, y](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), instance, 16);
                std::memcpy(buffer.data() + 16, &x, sizeof(x));
                std::memcpy(buffer.data() + 20, &y, sizeof(y));
            };
        } else if (op == "can_use_empower") {
            // can_use_empower <card guid> <building guid> — the engine's own
            // verdict before a targeted empower card is submitted.
            if (arguments.size() != 2) { fail("missing_arguments"); return true; }
            unsigned char card[16]{};
            unsigned char building[16]{};
            if (!parse_guid(arguments[0], card) || !parse_guid(arguments[1], building)) {
                fail("invalid_instance_id");
                return true;
            }
            std::vector<unsigned char> buffer;
            std::string why;
            const auto fill = [card, building](std::vector<unsigned char>& target) {
                std::memcpy(target.data(), card, 16);
                std::memcpy(target.data() + 16, building, 16);
            };
            if (!call_no_args(candidate_index, candidate_serial, "CanUseEmpowerCardOnBuilding",
                              buffer, why, fill, 33)) {
                fail(why.empty() ? "invoke_failed" : why.c_str());
                return true;
            }
            const bool allowed = buffer.size() > 32 && buffer[32] != 0;
            trace(std::string("can_use_empower=") + (allowed ? "1" : "0"));
            publish_action(allowed ? "empower_allowed" : "empower_rejected");
            action = {};
            return true;
        } else if (op == "use_empower") {
            // use_empower <card guid> <building guid> — one targeted empower
            // card (traffic, renovate, demolish) against an explicit building.
            // The request id is the action ticket, so the receipt is unique.
            if (arguments.size() != 2) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{};
            unsigned char card[16]{};
            unsigned char building[16]{};
            if (!parse_guid(ticket, request_id) || !parse_guid(arguments[0], card) ||
                !parse_guid(arguments[1], building)) {
                fail("invalid_instance_id");
                return true;
            }
            function = "RequestUseEmpowerCardWithRequestID";
            fill = [request_id, card, building](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), request_id, 16);
                std::memcpy(buffer.data() + 16, card, 16);
                std::memcpy(buffer.data() + 32, building, 16);
                buffer[48] = 0;
            };
        } else if (op == "can_rotate_building") {
            // can_rotate_building <instance guid> — the engine's own verdict.
            // Rotating needs legal free space around the building, so this is
            // the predicate to ask before trying.
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            unsigned char instance[16]{};
            if (!parse_guid(arguments[0], instance)) { fail("invalid_instance_id"); return true; }
            std::vector<unsigned char> buffer;
            std::string why;
            const auto fill = [instance](std::vector<unsigned char>& target) {
                std::memcpy(target.data(), instance, 16);
            };
            if (!call_no_args(candidate_index, candidate_serial, "CanRotatePlacedBuildingByID",
                              buffer, why, fill)) {
                fail(why.empty() ? "invoke_failed" : why.c_str());
                return true;
            }
            const bool allowed = !buffer.empty() && buffer.size() > 16 && buffer[16] != 0;
            trace(std::string("can_rotate=") + (allowed ? "1" : "0"));
            publish_action(allowed ? "rotate_allowed" : "rotate_blocked");
            action = {};
            return true;
        } else if (op == "rotate_building") {
            // rotate_building <instance guid>
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            unsigned char instance[16]{};
            if (!parse_guid(arguments[0], instance)) { fail("invalid_instance_id"); return true; }
            function = "RequestRotatePlacedBuildingByID";
            fill = [instance](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), instance, 16);
            };
        } else if (op == "pack_take") {
            // pack_take <index of the candidate to take>
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            int choice{};
            try {
                choice = std::stoi(arguments[0]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            trace("pack_take choice=" + std::to_string(choice));
            action.pack_take = true;
            action.pack_step = 0;
            action.pack_choice = choice;
            action.active = true;
            action.deadline = std::chrono::steady_clock::now() + 12000ms;
            if (ui != nullptr && ui->request_scan != nullptr) {
                AnomalyGenerationHandleV1 request{};
                static_cast<void>(ui->request_scan(ui->user, &request));
            }
            return true;
        } else if (op == "rescan") {
            if (ui == nullptr) {
                ui = anomaly::sdk::Host(host)
                    .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
            }
            if (ui == nullptr || ui->status == nullptr || ui->request_scan == nullptr) {
                fail("ui_buttons_unavailable");
                return true;
            }
            AnomalyNteUiButtonsStatusV1 before{sizeof(before)};
            if (ui->status(ui->user, &before).code) { fail("catalog_status_failed"); return true; }
            AnomalyGenerationHandleV1 request{};
            if (ui->request_scan(ui->user, &request).code) { fail("scan_refused"); return true; }
            trace("rescan requested");
            action.rescan_retry = true;
            action.rescan_before = before.catalog_sequence;
            action.active = true;
            action.deadline = std::chrono::steady_clock::now() + 6000ms;
            return true;
        } else if (op == "dump_ui") {
            std::string why;
            if (dump_controls(why)) {
                publish_action("dump_ready");
                action = {};
                return true;
            }
            if (why == "scan_requested") {
                action.click_retry = true;
                action.active = true;
                action.deadline = std::chrono::steady_clock::now() + 4000ms;
                return true;
            }
            fail(why.empty() ? "dump_failed" : why.c_str());
            return true;
        } else if (op == "click_force") {
            // click_force <pattern> <index> — reaches blocked targets too.
            if (arguments.size() != 2) { fail("missing_arguments"); return true; }
            int wanted{};
            try {
                wanted = std::stoi(arguments[1]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            AnomalyNteUiButtonSnapshotV1 button{sizeof(button)};
            if (!find_any(arguments[0].c_str(), wanted, button)) {
                fail("match_not_found");
                return true;
            }
            if (!click_forced(button)) { fail("click_refused"); return true; }
            trace(std::string("forced click on ") + button.name);
            publish_action("click_sent");
            action = {};
            return true;
        } else if (op == "click_nth") {
            if (arguments.size() != 2) { fail("missing_arguments"); return true; }
            int wanted{};
            try {
                wanted = std::stoi(arguments[1]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            std::string why;
            const char* outcome = click_nth(arguments[0], wanted, why);
            if (outcome == nullptr) { fail(why.empty() ? "click_failed" : why.c_str()); return true; }
            publish_action(outcome);
            action = {};
            return true;
        } else if (op == "click_index") {
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            int index{};
            try {
                index = std::stoi(arguments[0]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            std::string why;
            const char* outcome = click_index(index, why);
            if (outcome == nullptr) { fail(why.empty() ? "click_failed" : why.c_str()); return true; }
            publish_action(outcome);
            action = {};
            return true;
        } else if (op == "click_text") {
            // click_text <needle> [needle...] — first control that matches wins.
            if (arguments.empty()) { fail("missing_arguments"); return true; }
            std::string why;
            trace("click needles=" + std::to_string(arguments.size()));
            for (const auto& needle : arguments) {
                const char* outcome = click_text(needle, why);
                if (outcome != nullptr) {
                    trace("click matched");
                    publish_action(outcome);
                    action = {};
                    return true;
                }
                if (why == "scan_requested") {
                    trace("scan requested; retrying after the catalog is published");
                    action.click_retry = true;
                    action.active = true;
                    action.deadline = std::chrono::steady_clock::now() + 4000ms;
                    return true;
                }
            }
            fail(why.empty() ? "control_not_found" : why.c_str());
            return true;
        } else if (op == "pack_confirm" || op == "pack_skip") {
            // The pack's selection is an index array: the positions the player
            // picked in PendingPackCards. An empty array skips the pack.
            std::vector<std::int32_t> chosen;
            if (op == "pack_confirm") {
                if (arguments.empty()) { fail("missing_arguments"); return true; }
                for (const auto& argument : arguments) {
                    try {
                        chosen.push_back(std::stoi(argument));
                    } catch (...) {
                        fail("invalid_arguments");
                        return true;
                    }
                }
            }
            std::vector<unsigned char> storage(chosen.size() * sizeof(std::int32_t));
            if (!storage.empty()) std::memcpy(storage.data(), chosen.data(), storage.size());
            function = "RequestConfirmPackSelection";
            fill = [storage = std::move(storage), count = static_cast<std::int32_t>(chosen.size())](
                       std::vector<unsigned char>& buffer) {
                write_array_header(buffer, 0, storage.empty() ? nullptr : storage.data(), count);
            };
        } else if (op == "pack_confirm_by_id") {
            // pack_confirm_by_id <pack guid> [selected instance guid...]
            // With no instance the array is empty, which the RPC treats as skip.
            if (arguments.empty()) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{};
            unsigned char pack[16]{};
            if (arguments.size() > 17) { fail("too_many_pack_cards"); return true; }
            if (!parse_guid(ticket, request_id) || !parse_guid(arguments[0], pack)) {
                fail("invalid_pack_id");
                return true;
            }
            std::vector<unsigned char> chosen((arguments.size() - 1) * 16);
            for (std::size_t index = 1; index < arguments.size(); ++index) {
                if (!parse_guid(arguments[index], chosen.data() + (index - 1) * 16)) {
                    fail("invalid_instance_id");
                    return true;
                }
            }
            function = "RequestConfirmPackSelectionByID";
            fill = [request_id, pack, chosen = std::move(chosen),
                    count = static_cast<std::int32_t>(arguments.size() - 1)](
                       std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data() + 0, request_id, 16);
                std::memcpy(buffer.data() + 16, pack, 16);
                write_array_header(buffer, 32, chosen.data(), count);
            };
        } else if (op == "buy_pack" || op == "buy_coupon") {
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            int slot{};
            try {
                slot = std::stoi(arguments[0]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            function = op == "buy_pack" ? "RequestBuyCardPack" : "RequestBuyCoupon";
            fill = [slot](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), &slot, sizeof(slot));
            };
        } else if (op == "reroll") {
            // reroll <generation guid> <expected price>
            if (arguments.size() != 2) { fail("missing_arguments"); return true; }
            unsigned char request_id[16]{};
            unsigned char generation[16]{};
            if (!parse_guid(ticket, request_id) || !parse_guid(arguments[0], generation)) {
                fail("invalid_generation");
                return true;
            }
            std::int32_t price{};
            try {
                price = std::stoi(arguments[1]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            function = "RequestRerollShopByID";
            fill = [request_id, generation, price](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data() + 0, request_id, 16);
                std::memcpy(buffer.data() + 16, generation, 16);
                std::memcpy(buffer.data() + 32, &price, sizeof(price));
            };
        } else if (op == "toggle") {
            // Index-based selection: an independent path from the GUID call, so
            // a failure here separates "wrong function" from "wrong identity".
            if (arguments.size() != 1) { fail("missing_arguments"); return true; }
            int hand_index{};
            try {
                hand_index = std::stoi(arguments[0]);
            } catch (...) {
                fail("invalid_arguments");
                return true;
            }
            function = "RequestToggleCardSelected";
            immediate = true;
            fill = [hand_index](std::vector<unsigned char>& buffer) {
                std::memcpy(buffer.data(), &hand_index, sizeof(hand_index));
            };
        } else {
            function = action_function(op);
            if (function == nullptr) { fail("unsupported_op"); return true; }
            if (!arguments.empty()) { fail("unexpected_arguments"); return true; }
        }

        std::vector<unsigned char> buffer;
        std::string why;
        const std::size_t expected_size = op == "move_joker" ? 72 : op == "pack_confirm_by_id" ? 48 : op == "sell_joker" ? 36 : op == "use_empower" ? 49 : 0;
        if (!call_no_args(candidate_index, candidate_serial, function, buffer, why, fill, expected_size)) {
            fail(why.empty() ? "invoke_failed" : why.c_str());
            return true;
        }
        action.function = function;
        if (immediate) {
            publish_action("sent");
            action = {};
            return true;
        }
        action.active = true;
        action.deadline = std::chrono::steady_clock::now() + 2500ms;
        return true;
    }

    void handle(const std::string& ticket, std::uint32_t index, std::uint32_t serial) {
        hand_collector::Hand hand;
        // The host calls this from GameUpdate, so the callback is on the game
        // thread regardless of what the framework predicate can prove yet.
        thread_verified = is_game_thread();
        if (!ensure_registry()) {
            hand.state = "not_called";
            hand.reason = registry_reason;
        } else {
            hand = hand_collector::ReadHand(walker(), registry, index, serial);
            if (hand.state == "success" || hand.state == "empty") {
                candidate_index = index;
                candidate_serial = serial;
                remember_component(index, serial);
                write_schema(index, serial);
            }
        }
        const auto state = (hand.state == "success" || hand.state == "empty")
            ? snapshot_json(index, serial) : std::string{};
        reply(ticket, hand.reason, artifact(ticket, hand, index, serial, state));
    }

    void update() {
        const auto now = std::chrono::steady_clock::now();
        if (now < next) return;
        next = now + 120ms;
        if (action.active) { poll_action(); return; }
        if (claim_action()) return;
        if (directory.empty()) return;
        std::error_code error;
        fs::create_directories(directory, error);
        auto inbox = directory / L"request.txt";
        auto claimed = directory / L"claimed.txt";
        if (!MoveFileExW(inbox.c_str(), claimed.c_str(), MOVEFILE_REPLACE_EXISTING)) return;
        std::ifstream in(claimed);
        std::string ticket;
        unsigned long index{};
        unsigned long serial{};
        if (!(in >> ticket >> index >> serial) || ticket.size() != 32 ||
            ticket.find_first_not_of("0123456789abcdef") != std::string::npos ||
            index >= hand_collector::kMaximumObjects || serial == 0) {
            fs::remove(claimed, error);
            return;
        }
        in >> std::ws;
        if (!in.eof()) {   // trailing tokens belong to a newer protocol
            fs::remove(claimed, error);
            return;
        }
        handle(ticket, static_cast<std::uint32_t>(index), static_cast<std::uint32_t>(serial));
    }
};

AnomalyStatusV1 ANOMALY_CALL load(const AnomalyHostApiV1* api, void** context) {
    const AnomalyCoreServiceV1* core{};
    try {
        auto state = std::make_unique<Collector>();
        anomaly::sdk::Host host(api);
        state->host = api;
        state->ipc = host.Query<AnomalyIpcServiceV1>(ANOMALY_IPC_SERVICE_V1_ID).get();
        state->core = core = host.Query<AnomalyCoreServiceV1>(ANOMALY_CORE_SERVICE_V1_ID).get();
        state->signature = host.Query<AnomalySignatureServiceV1>(ANOMALY_SIGNATURE_SERVICE_V1_ID).get();
        state->names = host.Query<AnomalyUe5NamesServiceV1>(ANOMALY_UE5_NAMES_SERVICE_V1_ID).get();
        state->objects = host.Query<AnomalyUe5ObjectsServiceV1>(ANOMALY_UE5_OBJECTS_SERVICE_V1_ID).get();
        state->framework = host.Query<AnomalyUe5FrameworkServiceV1>(ANOMALY_UE5_FRAMEWORK_SERVICE_V1_ID).get();
        state->events = host.Query<AnomalyUe5ProcessEventServiceV1>(ANOMALY_UE5_PROCESS_EVENT_SERVICE_V1_ID).get();
        state->ui = host.Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        if (state->core == nullptr || state->signature == nullptr || state->names == nullptr) {
            return {ANOMALY_STATUS_V1_PERMISSION_DENIED};
        }
        const auto root = training::anomaly_root(training::package_directory(core), training::module_directory());
        state->home = training::training_home(root);
        *context = state.release();
        return anomaly::sdk::Ok();
    } catch (const std::exception& error) {
        training::log_startup_error(core, error.what());
        return {ANOMALY_STATUS_V1_FAILED};
    }
}

AnomalyStatusV1 ANOMALY_CALL start(void* context) {
    auto& state = *static_cast<Collector*>(context);
    try {
        state.session = host_directory(state.home);
        state.directory = state.session / L"hand";
        if (state.session.empty() || state.directory.empty()) return {ANOMALY_STATUS_V1_FAILED};
        fs::create_directories(state.directory);
    } catch (const std::exception& error) {
        training::log_startup_error(state.core, error.what());
        return {ANOMALY_STATUS_V1_FAILED};
    }
    return anomaly::sdk::Ok();
}

AnomalyStatusV1 ANOMALY_CALL stop(void* context, std::uint32_t) {
    auto& state=*static_cast<Collector*>(context);
    if(state.traffic_call.id && state.ipc && state.ipc->cancel)
        state.ipc->cancel(state.ipc->user,state.traffic_call);
    return anomaly::sdk::Ok();
}

void ANOMALY_CALL unload(void* context) { delete static_cast<Collector*>(context); }

void ANOMALY_CALL update(void* context, double) {
    auto& state = *static_cast<Collector*>(context);
    try {
        state.update();
    } catch (...) {}
}

}  // namespace

ANOMALY_SDK_EXPORT AnomalyStatusV1 ANOMALY_CALL AnomalyPluginEntryV1(AnomalyPluginDescriptorV1* descriptor) {
    if (descriptor == nullptr || descriptor->struct_size < sizeof(*descriptor)) {
        return {ANOMALY_STATUS_V1_INVALID_ARGUMENT};
    }
    *descriptor = {sizeof(*descriptor), ANOMALY_PLUGIN_API_V1_MAJOR, ANOMALY_PLUGIN_API_V1_MINOR,
                   StringView("research.nte-balatrolike-collector"), StringView("Balatro Hand Collector"),
                   StringView("Research"), StringView("1.0.13"),
                   load, start, stop, unload, update, nullptr, nullptr};
    return anomaly::sdk::Ok();
}
