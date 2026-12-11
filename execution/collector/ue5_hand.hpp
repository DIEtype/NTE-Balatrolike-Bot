#pragma once
// Read-only UE5 reflection walk for the Balatro-like activity component.
//
// Every offset below is a fact about the running NTE build, not a guess. Two
// independent on-disk profiles agree on all of them:
//   * Anomaly host profile: profiles/nte/nte-current.json (objects.*, object.*,
//     ustruct.*, ffield.*, fproperty.*)
//   * CityPaver plugin profile: profile/compatibility.profile.json (layout.*)
// The caller supplies the GObjects instruction address; this file never
// resolves a symbol and never calls into the engine.
#include <anomaly/sdk/cpp.hpp>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace hand_collector {

// FUObjectArray / TUObjectArray / FUObjectItem, UObject, UStruct, FField,
// FProperty. Values are byte offsets inside each structure.
struct Layout {
    // FUObjectArray. items points at an array of chunk pointers; each chunk
    // holds chunk_size FUObjectItem records of item_stride bytes.
    std::uint32_t items = 16;
    std::uint32_t max_count = 32;
    std::uint32_t count = 36;
    std::uint32_t max_chunks = 40;
    std::uint32_t num_chunks = 44;
    std::uint32_t chunk_size = 65536;
    std::uint32_t item_stride = 24;
    std::uint32_t item_object = 0;
    std::uint32_t item_serial = 16;
    // UObject.
    std::uint32_t object_internal_index = 12;
    std::uint32_t object_class = 16;
    std::uint32_t object_name = 24;
    // UStruct.
    std::uint32_t struct_super = 64;
    std::uint32_t struct_property_link = 112;
    std::uint32_t struct_children = 72;
    // UField (function objects hang off UStruct::Children and chain by Next).
    std::uint32_t ufield_next = 40;
    // UFunction.
    std::uint32_t function_flags = 176;
    std::uint32_t function_num_parms = 180;
    std::uint32_t function_parms_size = 182;
    std::uint32_t function_return_offset = 184;
    // FField / FProperty.
    std::uint32_t field_class = 8;
    std::uint32_t field_name = 32;
    std::uint32_t field_next = 24;          // FField::Next: not the property chain
    std::uint32_t property_array_dim = 48;
    std::uint32_t property_element_size = 52;
    std::uint32_t property_flags = 56;
    std::uint32_t property_offset = 68;
    std::uint32_t property_link_next = 72;
    // Subclasses.
    std::uint32_t struct_property_struct = 112;
    std::uint32_t array_property_inner = 120;
    std::uint32_t bool_property_byte_offset = 113;
    std::uint32_t bool_property_byte_mask = 115;
};

inline constexpr std::uint32_t kMaximumObjects = 16u * 1024u * 1024u;
inline constexpr std::uint32_t kMaximumChunks = 4096u;
inline constexpr std::uint32_t kMaximumProperties = 4096u;   // NTE blueprints reach 777
inline constexpr std::uint32_t kMaximumClassDepth = 64u;
inline constexpr std::uint32_t kMaximumHandCards = 64u;
inline constexpr std::uint32_t kMaximumNameLength = 512u;

struct NameValue {
    std::uint32_t id{};
    std::uint32_t number{};
};
static_assert(sizeof(NameValue) == 8, "FName is two 32-bit words");

struct ArrayHeader {
    std::uintptr_t data{};
    std::int32_t count{};
    std::int32_t capacity{};
};
static_assert(sizeof(ArrayHeader) == 16, "TArray header is data/num/max");

inline bool aligned(std::uintptr_t value, std::size_t alignment) {
    return value != 0 && (value % alignment) == 0;
}

using ReadBytes = bool (*)(void* user, std::uintptr_t address, void* destination, std::size_t size);

// Thin wrapper over a byte reader so the walk can be driven by host memory, a
// synthetic image, or anything else.
class Memory {
public:
    Memory() = default;
    Memory(ReadBytes read, void* user) noexcept : read_(read), user_(user) {}
    [[nodiscard]] bool Raw(std::uintptr_t address, void* destination, std::size_t size) const {
        return read_ != nullptr && read_(user_, address, destination, size);
    }
    template <class T>
    [[nodiscard]] bool Get(std::uintptr_t address, T& value) const {
        return Raw(address, &value, sizeof(value));
    }
private:
    ReadBytes read_{};
    void* user_{};
};

// A resolved property: its descriptor address, storage offset and element size.
struct Field {
    std::uintptr_t descriptor{};
    std::int32_t offset{-1};
    std::int32_t element_size{};
    std::string name;
};

struct Registry {
    std::uintptr_t base{};
    std::uintptr_t items{};
    std::uint32_t count{};
    std::uint32_t max_count{};
    std::uint32_t num_chunks{};
    std::uint32_t max_chunks{};
    std::uint32_t chunk_size{};
    std::uint32_t item_stride{};
};

class Walker {
public:
    Walker(Memory memory, Layout layout, const AnomalyUe5NamesServiceV1* names) noexcept
        : memory_(memory), layout_(layout), names_(names) {}

    // GObjects is reached through one RIP-relative load; the host profile
    // records addend -16 because the instruction reads ObjObjects.Objects.
    [[nodiscard]] bool OpenRegistry(std::uintptr_t instruction, Registry& registry, std::string& reason) const {
        if (instruction == 0) { reason = "gobjects_unresolved"; return false; }
        std::int32_t displacement{};
        if (!memory_.Get(instruction + 3, displacement)) { reason = "gobjects_unreadable"; return false; }
        const auto base = static_cast<std::uintptr_t>(
            static_cast<std::intptr_t>(instruction) + 7 + static_cast<std::intptr_t>(displacement) - 16);
        if (!aligned(base, 8)) { reason = "registry_misaligned"; return false; }
        Registry next;
        next.base = base;
        if (!memory_.Get(base + layout_.items, next.items) || !aligned(next.items, 8) ||
            !memory_.Get(base + layout_.max_count, next.max_count) ||
            !memory_.Get(base + layout_.count, next.count) ||
            !memory_.Get(base + layout_.max_chunks, next.max_chunks) ||
            !memory_.Get(base + layout_.num_chunks, next.num_chunks)) {
            reason = "registry_unreadable";
            return false;
        }
        next.chunk_size = layout_.chunk_size;
        next.item_stride = layout_.item_stride;
        if (next.count == 0 || next.count > next.max_count || next.max_count > kMaximumObjects ||
            next.num_chunks == 0 || next.num_chunks > next.max_chunks || next.max_chunks > kMaximumChunks) {
            reason = "registry_inconsistent";
            return false;
        }
        const auto required = (next.count + next.chunk_size - 1u) / next.chunk_size;
        if (required > next.num_chunks) { reason = "registry_chunks_missing"; return false; }
        registry = next;
        return true;
    }

    // index/serial -> UObject*, with the serial and InternalIndex cross-checks
    // the host applies in the same situation.
    [[nodiscard]] bool Object(const Registry& registry, std::uint32_t index, std::uint32_t serial,
                              std::uintptr_t& object, std::string& reason) const {
        if (registry.items == 0) { reason = "registry_unavailable"; return false; }
        if (index >= registry.count) { reason = "object_index_out_of_range"; return false; }
        const std::uint32_t page = index / registry.chunk_size;
        const std::uint32_t slot = index % registry.chunk_size;
        if (page >= registry.num_chunks) { reason = "object_chunk_out_of_range"; return false; }
        std::uintptr_t chunk{};
        std::uintptr_t candidate{};
        std::uint32_t actual_serial{};
        std::int32_t internal_index{};
        if (!memory_.Get(registry.items + static_cast<std::uintptr_t>(page) * sizeof(std::uintptr_t), chunk) ||
            !aligned(chunk, 8)) {
            reason = "object_chunk_unreadable";
            return false;
        }
        const auto item = chunk + static_cast<std::uintptr_t>(slot) * registry.item_stride;
        if (!memory_.Get(item + layout_.item_object, candidate) ||
            !memory_.Get(item + layout_.item_serial, actual_serial)) {
            reason = "object_slot_unreadable";
            return false;
        }
        if (candidate == 0) { reason = "object_slot_empty"; return false; }
        if (actual_serial != serial) { reason = "stale_object_serial"; return false; }
        if (!memory_.Get(candidate + layout_.object_internal_index, internal_index) ||
            internal_index != static_cast<std::int32_t>(index)) {
            reason = "object_identity_changed";
            return false;
        }
        if (!aligned(candidate, 8)) { reason = "object_misaligned"; return false; }
        object = candidate;
        return true;
    }

    [[nodiscard]] std::string Name(NameValue value) const {
        if (names_ == nullptr || names_->resolve_utf8 == nullptr || value.id == 0) return {};
        std::size_t size{};
        if (names_->resolve_utf8(names_->user, value.id, nullptr, &size).code != ANOMALY_STATUS_V1_OK ||
            size < 2 || size > kMaximumNameLength) {
            return {};
        }
        std::string text(size, '\0');
        if (names_->resolve_utf8(names_->user, value.id, text.data(), &size).code != ANOMALY_STATUS_V1_OK ||
            size > text.size()) {
            return {};
        }
        text.resize(size);
        if (const auto nul = text.find('\0'); nul != std::string::npos) text.resize(nul);
        if (value.number != 0) text += "_" + std::to_string(value.number - 1);
        return text;
    }

    [[nodiscard]] std::string NameAt(std::uintptr_t address) const {
        NameValue value{};
        return memory_.Get(address, value) ? Name(value) : std::string{};
    }

    // FName text without the "number" suffix: configuration row keys carry no
    // number, and a duplicate name must not turn into "<name>_<n>" here.
    [[nodiscard]] std::string NameBase(NameValue value) const {
        const auto text = Name(value);
        if (value.number == 0) return text;
        const auto suffix = "_" + std::to_string(value.number - 1);
        return text.size() > suffix.size() && text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0
            ? text.substr(0, text.size() - suffix.size())
            : text;
    }

    // Class name of a property descriptor: FField::ClassPrivate -> FFieldClass::Name.
    [[nodiscard]] std::string FieldClass(std::uintptr_t descriptor) const {
        std::uintptr_t type{};
        if (!memory_.Get(descriptor + layout_.field_class, type) || type == 0) return {};
        return NameAt(type);
    }

    // Walk one UStruct's PropertyLink chain, then its SuperStruct chain. The
    // engine's own linked-list walk stops at the first class; NTE blueprints
    // exceed any small bound, so the bound is generous and the chain is walked
    // to its end.
    [[nodiscard]] bool FindField(std::uintptr_t structure, std::string_view target, Field& result,
                                 std::string& reason) const {
        if (structure == 0) { reason = "structure_unavailable"; return false; }
        for (std::uint32_t depth = 0; structure != 0 && depth < kMaximumClassDepth; ++depth) {
            std::uintptr_t field{};
            if (!memory_.Get(structure + layout_.struct_property_link, field)) {
                reason = "property_link_unreadable";
                return false;
            }
            for (std::uint32_t index = 0; field != 0 && index < kMaximumProperties; ++index) {
                NameValue name{};
                std::int32_t offset{};
                std::int32_t size{};
                if (!memory_.Get(field + layout_.field_name, name) ||
                    !memory_.Get(field + layout_.property_offset, offset) ||
                    !memory_.Get(field + layout_.property_element_size, size)) {
                    reason = "property_unreadable";
                    return false;
                }
                const auto text = Name(name);
                if (text == target) {
                    if (offset < 0) { reason = "property_offset_invalid"; return false; }
                    result = Field{field, offset, size, text};
                    return true;
                }
                std::uintptr_t next{};
                if (!memory_.Get(field + layout_.property_link_next, next) || next == field) {
                    reason = "property_chain_broken";
                    return false;
                }
                field = next;
            }
            std::uintptr_t parent{};
            if (!memory_.Get(structure + layout_.struct_super, parent) || parent == structure) {
                reason = "property_missing";
                return false;
            }
            structure = parent;
        }
        reason = "property_missing";
        return false;
    }

    // Enumerate every property of a struct and its ancestors in declaration
    // order. The live component publishes its own schema this way, so a field
    // list never has to be guessed from the decompiled plugin.
    template <class Visit>
    bool ForEachField(std::uintptr_t structure, std::uint32_t limit, Visit&& visit, std::string& reason) const {
        if (structure == 0) { reason = "structure_unavailable"; return false; }
        std::uint32_t emitted = 0;
        for (std::uint32_t depth = 0; structure != 0 && depth < kMaximumClassDepth; ++depth) {
            std::uintptr_t field{};
            if (!memory_.Get(structure + layout_.struct_property_link, field)) {
                reason = "property_link_unreadable";
                return false;
            }
            for (std::uint32_t index = 0; field != 0 && index < kMaximumProperties; ++index) {
                NameValue name{};
                std::int32_t offset{};
                std::int32_t size{};
                std::uint32_t dimension{};
                if (!memory_.Get(field + layout_.field_name, name) ||
                    !memory_.Get(field + layout_.property_offset, offset) ||
                    !memory_.Get(field + layout_.property_element_size, size)) {
                    reason = "property_unreadable";
                    return false;
                }
                static_cast<void>(memory_.Get(field + layout_.property_array_dim, dimension));
                if (emitted++ >= limit) { reason = "property_limit"; return false; }
                visit(field, Name(name), FieldClass(field), offset, size, dimension);
                std::uintptr_t next{};
                if (!memory_.Get(field + layout_.property_link_next, next) || next == field) {
                    reason = "property_chain_broken";
                    return false;
                }
                field = next;
            }
            std::uintptr_t parent{};
            if (!memory_.Get(structure + layout_.struct_super, parent) || parent == structure) break;
            structure = parent;
        }
        return true;
    }

    [[nodiscard]] bool ReadArray(std::uintptr_t object, std::int32_t offset, ArrayHeader& header,
                                 std::string& reason, std::uint32_t maximum_count = kMaximumHandCards) const {
        if (object == 0 || offset < 0) { reason = "array_address_invalid"; return false; }
        if (!memory_.Get(object + static_cast<std::uintptr_t>(offset), header)) {
            reason = "array_header_unreadable";
            return false;
        }
        if (header.count < 0 || header.capacity < header.count ||
            static_cast<std::uint32_t>(header.count) > maximum_count) {
            reason = "array_count_invalid";
            return false;
        }
        if (header.count > 0 && (header.data == 0 || !aligned(header.data, 4))) {
            reason = "array_data_invalid";
            return false;
        }
        return true;
    }

    [[nodiscard]] Memory memory() const noexcept { return memory_; }
    [[nodiscard]] const Layout& layout() const noexcept { return layout_; }

private:
    Memory memory_;
    Layout layout_;
    const AnomalyUe5NamesServiceV1* names_{};
};

// One observed card. Fields that were not exported stay absent instead of
// being filled with zero, false or an empty list.
struct Card {
    std::string instance_id;   // 32 hex digits, FGuid::ToString(EGuidFormats::Digits)
    std::string instance_payload;  // same GUID in memory byte order
    std::string card_id;       // FName of the configuration row
    std::uint32_t array_index{};
    std::optional<bool> selected;
    std::optional<std::int32_t> shop_final_price;
    std::optional<std::int32_t> upgrade_level;
};

struct Hand {
    std::string state;                        // success | empty | <reason>
    std::string reason;
    std::vector<Card> cards;
    std::vector<std::string> fields_read;     // optional fields that resolved
    std::optional<std::int32_t> hand_offset;
    std::optional<std::int32_t> card_offset;
    std::optional<std::int32_t> guid_offset;
    std::optional<std::int32_t> element_size;
};

namespace detail {
// FGuid is four little-endian words A,B,C,D. FGuid::ToString(Digits) prints
// them in that order; the raw payload prints them in memory order. Both are
// published because the historical replay in this project kept the payload
// bytes, while CityPaver's own log kept the four decimal words.
inline std::string GuidWords(const unsigned char* bytes) {
    static constexpr char kDigits[] = "0123456789abcdef";
    std::string text;
    text.reserve(32);
    for (int word = 0; word < 4; ++word) {
        for (int byte = 3; byte >= 0; --byte) {
            const unsigned char value = bytes[word * 4 + byte];
            text.push_back(kDigits[value >> 4]);
            text.push_back(kDigits[value & 0x0f]);
        }
    }
    return text;
}
inline std::string GuidPayload(const unsigned char* bytes) {
    static constexpr char kDigits[] = "0123456789abcdef";
    std::string text;
    text.reserve(32);
    for (int index = 0; index < 16; ++index) {
        text.push_back(kDigits[bytes[index] >> 4]);
        text.push_back(kDigits[bytes[index] & 0x0f]);
    }
    return text;
}
}  // namespace detail

// Resolve HandCards, its element struct, and the two identity fields, then copy
// the ordered array. Read-only: no getter is called and no engine memory is
// written.
[[nodiscard]] inline Hand ReadHand(const Walker& walker, const Registry& registry, std::uint32_t index,
                                   std::uint32_t serial) {
    Hand hand;
    std::string reason;
    std::uintptr_t component{};
    if (!walker.Object(registry, index, serial, component, reason)) {
        hand.state = "candidate_changed";
        hand.reason = reason;
        return hand;
    }
    if (walker.NameAt(component + walker.layout().object_name).starts_with("Default__")) {
        hand.state = "candidate_changed";
        hand.reason = "candidate_changed";
        return hand;
    }
    std::uintptr_t component_class{};
    if (!walker.memory().Get(component + walker.layout().object_class, component_class) || component_class == 0) {
        hand.state = "parse_failed";
        hand.reason = "component_class_unreadable";
        return hand;
    }
    Field hand_field;
    if (!walker.FindField(component_class, "HandCards", hand_field, reason)) {
        hand.state = "hand_property_missing";
        hand.reason = reason;
        return hand;
    }
    hand.hand_offset = hand_field.offset;
    if (walker.FieldClass(hand_field.descriptor) != "ArrayProperty") {
        hand.state = "hand_property_schema_mismatch";
        hand.reason = "hand_not_array";
        return hand;
    }
    std::uintptr_t inner{};
    if (!walker.memory().Get(hand_field.descriptor + walker.layout().array_property_inner, inner) || inner == 0 ||
        walker.FieldClass(inner) != "StructProperty") {
        hand.state = "hand_property_schema_mismatch";
        hand.reason = "hand_element_not_struct";
        return hand;
    }
    std::uintptr_t element_struct{};
    std::int32_t element_size{};
    if (!walker.memory().Get(inner + walker.layout().struct_property_struct, element_struct) || element_struct == 0 ||
        !walker.memory().Get(inner + walker.layout().property_element_size, element_size) || element_size <= 0) {
        hand.state = "hand_property_schema_mismatch";
        hand.reason = "hand_element_struct_unreadable";
        return hand;
    }
    // The element type the installed CityPaver configuration expects for this
    // build. A mismatch means the caller's offsets belong to another build.
    if (element_size != 168) {
        hand.state = "hand_property_schema_mismatch";
        hand.reason = "hand_element_size_" + std::to_string(element_size);
        return hand;
    }
    hand.element_size = element_size;
    Field card_field;
    Field guid_field;
    if (!walker.FindField(element_struct, "CardID", card_field, reason)) {
        hand.state = "hand_property_schema_mismatch";
        hand.reason = "card_id_missing";
        return hand;
    }
    if (!walker.FindField(element_struct, "InstanceID", guid_field, reason)) {
        hand.state = "hand_property_schema_mismatch";
        hand.reason = "instance_id_missing";
        return hand;
    }
    hand.card_offset = card_field.offset;
    hand.guid_offset = guid_field.offset;

    // Dynamic attributes are optional; each one is reported only when it
    // resolves at the expected width.
    std::optional<Field> selected_field;
    std::optional<Field> price_field;
    std::optional<Field> upgrade_field;
    for (const auto* name : {"bIsSelected", "ShopFinalPrice", "UpgradeLevel"}) {
        Field candidate;
        std::string ignored;
        if (!walker.FindField(element_struct, name, candidate, ignored)) continue;
        const auto type = walker.FieldClass(candidate.descriptor);
        if (std::string_view(name) == "bIsSelected" && type == "BoolProperty") selected_field = candidate;
        if (std::string_view(name) == "ShopFinalPrice" && type == "IntProperty") price_field = candidate;
        if (std::string_view(name) == "UpgradeLevel" && type == "IntProperty") upgrade_field = candidate;
    }
    if (selected_field) hand.fields_read.emplace_back("bIsSelected");
    if (price_field) hand.fields_read.emplace_back("ShopFinalPrice");
    if (upgrade_field) hand.fields_read.emplace_back("UpgradeLevel");

    ArrayHeader array;
    if (!walker.ReadArray(component, hand_field.offset, array, reason)) {
        hand.state = "parse_failed";
        hand.reason = reason;
        return hand;
    }
    std::vector<Card> rows;
    rows.reserve(static_cast<std::size_t>(array.count));
    for (std::int32_t position = 0; position < array.count; ++position) {
        const auto element = array.data + static_cast<std::uintptr_t>(position) * static_cast<std::uintptr_t>(element_size);
        NameValue card_name{};
        unsigned char guid[16]{};
        if (!walker.memory().Get(element + static_cast<std::uintptr_t>(card_field.offset), card_name) ||
            !walker.memory().Raw(element + static_cast<std::uintptr_t>(guid_field.offset), guid, sizeof(guid))) {
            hand.state = "parse_failed";
            hand.reason = "element_unreadable";
            return hand;
        }
        Card row;
        row.array_index = static_cast<std::uint32_t>(position);
        row.instance_id = detail::GuidWords(guid);
        row.instance_payload = detail::GuidPayload(guid);
        row.card_id = walker.NameBase(card_name);
        if (row.instance_id.find_first_not_of('0') == std::string::npos || row.card_id.empty()) {
            hand.state = "invalid_property_ids";
            hand.reason = "element_identity_invalid";
            return hand;
        }
        if (selected_field) {
            unsigned char offset_byte{};
            unsigned char mask{};
            if (walker.memory().Get(selected_field->descriptor + walker.layout().bool_property_byte_offset, offset_byte) &&
                walker.memory().Get(selected_field->descriptor + walker.layout().bool_property_byte_mask, mask) &&
                mask != 0) {
                unsigned char value{};
                if (walker.memory().Get(element + static_cast<std::uintptr_t>(selected_field->offset) + offset_byte, value)) {
                    row.selected = (value & mask) != 0;
                }
            }
        }
        if (price_field) {
            std::int32_t value{};
            if (walker.memory().Get(element + static_cast<std::uintptr_t>(price_field->offset), value)) {
                row.shop_final_price = value;
            }
        }
        if (upgrade_field) {
            std::int32_t value{};
            if (walker.memory().Get(element + static_cast<std::uintptr_t>(upgrade_field->offset), value)) {
                row.upgrade_level = value;
            }
        }
        rows.push_back(std::move(row));
    }
    for (std::size_t left = 0; left < rows.size(); ++left) {
        for (std::size_t right = left + 1; right < rows.size(); ++right) {
            if (rows[left].instance_id == rows[right].instance_id) {
                hand.state = "invalid_property_ids";
                hand.reason = "duplicate_instance_id";
                return hand;
            }
        }
    }
    hand.cards = std::move(rows);
    hand.state = hand.cards.empty() ? "empty" : "success";
    hand.reason = hand.cards.empty() ? "empty_hand" : "ok";
    return hand;
}

}  // namespace hand_collector
