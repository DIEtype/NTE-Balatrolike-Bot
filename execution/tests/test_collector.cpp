// Offline test for the reflection walk. Builds a synthetic UE image that uses
// the same offsets the NTE build publishes, then asserts the walker recovers
// the hand exactly as a live read would.
#include "../collector/collector.cpp"
#include <cassert>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <vector>

namespace {

constexpr std::uintptr_t kBase = 0x10000000;
constexpr std::size_t kSize = 0x100000;

struct Image {
    std::vector<unsigned char> bytes = std::vector<unsigned char>(kSize, 0);

    std::uintptr_t address(std::size_t offset) const { return kBase + offset; }

    template <class T>
    void put(std::size_t offset, T value) {
        std::memcpy(bytes.data() + offset, &value, sizeof(value));
    }
    void put_bytes(std::size_t offset, const void* source, std::size_t size) {
        std::memcpy(bytes.data() + offset, source, size);
    }
    void put_address(std::size_t offset, std::size_t target) {
        put<std::uintptr_t>(offset, target == 0 ? 0 : address(target));
    }
};

struct Names {
    std::map<std::uint32_t, std::string> table;
    std::uint32_t next{1};

    std::uint32_t add(const std::string& text) {
        const auto id = next++;
        table[id] = text;
        return id;
    }

    static AnomalyStatusV1 ANOMALY_CALL resolve(void* user, std::uint32_t id, char* destination, std::size_t* size) {
        auto& self = *static_cast<Names*>(user);
        const auto found = self.table.find(id);
        if (found == self.table.end()) return {ANOMALY_STATUS_V1_NOT_FOUND};
        const auto required = found->second.size() + 1;
        if (destination == nullptr) { *size = required; return {ANOMALY_STATUS_V1_OK}; }
        if (*size < required) return {ANOMALY_STATUS_V1_BUFFER_TOO_SMALL};
        std::memcpy(destination, found->second.c_str(), required);
        *size = required;
        return {ANOMALY_STATUS_V1_OK};
    }
};

struct Fixture {
    Image image;
    Names names;
    hand_collector::Layout layout;

    // Region layout inside the synthetic image.
    std::size_t registry{0x1000};
    std::size_t chunk_table{0x2000};
    std::size_t chunk{0x3000};
    std::size_t objects{0x4000};
    std::size_t class_object{0x5000};
    std::size_t ffield_class_array{0x6000};
    std::size_t ffield_class_struct{0x6100};
    std::size_t ffield_class_name{0x6200};
    std::size_t ffield_class_int{0x6300};
    std::size_t ffield_class_bool{0x6400};
    std::size_t card_id_field{0x7000};
    std::size_t instance_field{0x7100};
    std::size_t price_field{0x7200};
    std::size_t selected_field{0x7300};
    std::size_t inner_field{0x7400};
    std::size_t hand_field{0x7500};
    std::size_t element_struct{0x8000};
    std::size_t elements{0x9000};

    std::uint32_t class_name_id{};
    std::uint32_t name_property_id{};
    std::uint32_t struct_name_id{};
    std::uint32_t array_name_id{};
    std::uint32_t int_name_id{};
    std::uint32_t bool_name_id{};
    std::uint32_t hand_name_id{};
    std::uint32_t card_name_id{};
    std::uint32_t guid_name_id{};
    std::uint32_t price_name_id{};
    std::uint32_t selected_name_id{};
    std::vector<std::uint32_t> card_names;

    static constexpr std::uint32_t kIndex = 433024;
    static constexpr std::uint32_t kSerial = 117178;
    static constexpr std::int32_t kElementSize = 168;

    explicit Fixture(bool with_dynamic_fields = true) {
        class_name_id = names.add("Object");
        name_property_id = names.add("NameProperty");
        struct_name_id = names.add("StructProperty");
        array_name_id = names.add("ArrayProperty");
        int_name_id = names.add("IntProperty");
        bool_name_id = names.add("BoolProperty");
        hand_name_id = names.add("HandCards");
        card_name_id = names.add("CardID");
        guid_name_id = names.add("InstanceID");
        price_name_id = names.add("ShopFinalPrice");
        selected_name_id = names.add("bIsSelected");
        for (const auto* name : {"BikeStation", "DumplingStall", "ArcadeShop", "GachaStore", "StreetStall"}) {
            card_names.push_back(names.add(name));
        }

        // FFieldClass: NamePrivate is an FName at offset 0.
        for (const auto& entry : std::initializer_list<std::pair<std::size_t, std::uint32_t>>{
                 {ffield_class_name, name_property_id},
                 {ffield_class_struct, struct_name_id},
                 {ffield_class_array, array_name_id},
                 {ffield_class_int, int_name_id},
                 {ffield_class_bool, bool_name_id}}) {
            image.put<std::uint32_t>(entry.first, entry.second);
        }

        // GObjects instruction: "48 8B 05 <disp32>" loading &registry (+16) in
        // the real build; the fake keeps the same shape so OpenRegistry's
        // displacement arithmetic is exercised.
        const std::size_t instruction = 0x100;
        image.put<std::uint8_t>(instruction + 0, 0x48);
        image.put<std::uint8_t>(instruction + 1, 0x8B);
        image.put<std::uint8_t>(instruction + 2, 0x05);
        const auto target = static_cast<std::intptr_t>(image.address(registry) + 16);
        const auto displacement = static_cast<std::int32_t>(target - static_cast<std::intptr_t>(image.address(instruction) + 7));
        image.put<std::int32_t>(instruction + 3, displacement);
        instruction_address = image.address(instruction);

        // FUObjectArray: items/count/max_count/max_chunks/num_chunks.
        image.put_address(registry + 16, chunk_table);
        image.put<std::uint32_t>(registry + 32, 8 * 65536);
        image.put<std::uint32_t>(registry + 36, 8 * 65536);
        image.put<std::uint32_t>(registry + 40, 8);
        image.put<std::uint32_t>(registry + 44, 8);
        image.put_address(chunk_table + 8 * (kIndex / 65536), chunk);

        // Component object.
        const auto object = objects;
        image.put<std::uint32_t>(object + 12, kIndex);
        image.put_address(object + 16, class_object);
        image.put<std::uint32_t>(object + 24, names.add("HTBalatroLikeComponent"));
        const std::size_t item = chunk + (kIndex % 65536) * 24;
        image.put_address(item + 0, object);
        image.put<std::uint32_t>(item + 16, kSerial);

        // Class property chain: HandCards -> element struct.
        image.put_address(class_object + 112, hand_field);
        image.put_address(hand_field + 8, ffield_class_array);
        image.put<std::uint32_t>(hand_field + 32, hand_name_id);
        image.put<std::int32_t>(hand_field + 52, 16);
        image.put<std::int32_t>(hand_field + 68, 0x50);
        image.put_address(hand_field + 72, 0);
        image.put_address(hand_field + 120, inner_field);

        image.put_address(inner_field + 8, ffield_class_struct);
        image.put<std::int32_t>(inner_field + 52, kElementSize);
        image.put<std::uint32_t>(inner_field + 32, 0u);   // unnamed element property
        image.put_address(inner_field + 72, 0);
        image.put_address(inner_field + 112, element_struct);

        // Element struct property chain: CardID -> InstanceID -> [dynamic].
        image.put_address(element_struct + 112, card_id_field);
        image.put_address(card_id_field + 8, ffield_class_name);
        image.put<std::uint32_t>(card_id_field + 32, card_name_id);
        image.put<std::int32_t>(card_id_field + 52, 8);
        image.put<std::int32_t>(card_id_field + 68, 0);
        image.put_address(card_id_field + 72, instance_field);

        image.put_address(instance_field + 8, ffield_class_struct);
        image.put<std::uint32_t>(instance_field + 32, guid_name_id);
        image.put<std::int32_t>(instance_field + 52, 16);
        image.put<std::int32_t>(instance_field + 68, 132);
        image.put_address(instance_field + 72, with_dynamic_fields ? price_field : 0);

        image.put_address(price_field + 8, ffield_class_int);
        image.put<std::uint32_t>(price_field + 32, price_name_id);
        image.put<std::int32_t>(price_field + 52, 4);
        image.put<std::int32_t>(price_field + 68, 0x40);
        image.put_address(price_field + 72, with_dynamic_fields ? selected_field : 0);

        image.put_address(selected_field + 8, ffield_class_bool);
        image.put<std::uint32_t>(selected_field + 32, selected_name_id);
        image.put<std::int32_t>(selected_field + 52, 1);
        image.put<std::int32_t>(selected_field + 68, 0x48);
        image.put<std::uint8_t>(selected_field + 113, 0);
        image.put<std::uint8_t>(selected_field + 115, 1);
        image.put_address(selected_field + 72, 0);

        // Array header and five elements.
        image.put_address(object + 0x50, elements);
        image.put<std::int32_t>(object + 0x50 + 8, 5);
        image.put<std::int32_t>(object + 0x50 + 12, 5);
        for (int position = 0; position < 5; ++position) {
            const auto element = elements + static_cast<std::size_t>(position) * kElementSize;
            image.put<std::uint32_t>(element + 0, card_names[static_cast<std::size_t>(position)]);
            for (int byte = 0; byte < 16; ++byte) {
                image.put<std::uint8_t>(element + 132 + byte,
                    static_cast<unsigned char>(0x11 * (position + 1) + byte));
            }
            if (with_dynamic_fields) {
                image.put<std::int32_t>(element + 0x40, 7 + position);
                image.put<std::uint8_t>(element + 0x48, position == 2 ? 1 : 0);
            }
        }

        names_service.struct_size = sizeof(names_service);
        names_service.service_version = 2;
        names_service.user = &names;
        names_service.resolve_utf8 = &Names::resolve;
    }

    std::uintptr_t instruction_address{};
    AnomalyUe5NamesServiceV1 names_service{};

    static bool ANOMALY_CALL read(void* user, std::uintptr_t address, void* destination, std::size_t size) {
        auto& self = *static_cast<Fixture*>(user);
        if (address < kBase) return false;
        const auto offset = static_cast<std::size_t>(address - kBase);
        if (offset > kSize || size > kSize - offset) return false;
        std::memcpy(destination, self.image.bytes.data() + offset, size);
        return true;
    }

    hand_collector::Walker walker() {
        return hand_collector::Walker{hand_collector::Memory{&Fixture::read, this}, layout, &names_service};
    }

    void set_strategy_rack(std::int32_t count) {
        constexpr std::size_t rack_field = 0xa000, rack_inner = 0xa100, rack_struct = 0xa200;
        constexpr std::size_t card = 0xa300, slot = 0xa400, bonus = 0xa500;
        constexpr std::size_t effects = 0xa600, effects_inner = 0xa700, guid_struct = 0xa800;
        constexpr std::size_t float_class = 0xa900, values = 0x20000, effect_values = 0x30000;
        constexpr std::int32_t rack_offset = 0x70, stride = 176;
        const auto field = [&](std::size_t address, const char* name, std::size_t type,
                               int size, int offset, std::size_t next = 0) {
            image.put_address(address + 8, type);
            image.put<std::uint32_t>(address + 32, names.add(name));
            image.put<std::int32_t>(address + 52, size);
            image.put<std::int32_t>(address + 68, offset);
            image.put_address(address + 72, next);
        };
        image.put_address(hand_field + 72, rack_field);
        field(rack_field, "Jokers", ffield_class_array, 16, rack_offset);
        image.put_address(rack_field + 120, rack_inner);
        field(rack_inner, "JokerEntry", ffield_class_struct, stride, 0);
        image.put_address(rack_inner + 112, rack_struct);
        image.put_address(rack_struct + 112, card);
        field(card, "Card", ffield_class_struct, kElementSize, 0, slot);
        image.put_address(card + 112, element_struct);
        field(slot, "SlotIndex", ffield_class_int, 4, 168, bonus);
        image.put<std::uint32_t>(float_class, names.add("FloatProperty"));
        field(bonus, "PermanentMultBonus", float_class, 4, 172);
        image.put_address(selected_field + 72, effects);
        field(effects, "AttachEffects", ffield_class_array, 16, 152);
        image.put_address(effects + 120, effects_inner);
        field(effects_inner, "Effect", ffield_class_int, 4, 0);
        image.put_address(instance_field + 112, guid_struct);
        image.put<std::uint32_t>(guid_struct + 24, names.add("Guid"));
        image.put(objects + rack_offset, hand_collector::ArrayHeader{image.address(values), count, count});
        for (int position = 0; position < count; ++position) {
            const auto row = values + position * stride;
            image.put(row, card_names.front());
            image.put<std::uint32_t>(row + 132, static_cast<std::uint32_t>(position + 1));
            image.put(row + 152, hand_collector::ArrayHeader{image.address(effect_values + position * 4), 1, 1});
            image.put<std::int32_t>(effect_values + position * 4, 2);
            image.put<std::int32_t>(row + 168, position);
            image.put<float>(row + 172, static_cast<float>(position) + .5f);
        }
    }
};

void expect(bool condition, const char* what) {
    if (!condition) {
        std::printf("FAIL %s\n", what);
        std::exit(1);
    }
}

}  // namespace

int main() {
    {
        Fixture fixture;
        auto walker = fixture.walker();
        hand_collector::Registry registry;
        std::string reason;
        expect(walker.OpenRegistry(fixture.instruction_address, registry, reason), "open registry");
        expect(registry.count == 8 * 65536, "registry count");
        expect(registry.base == kBase + fixture.registry, "registry base");

        const auto hand = hand_collector::ReadHand(walker, registry, Fixture::kIndex, Fixture::kSerial);
        expect(hand.state == "success", hand.reason.c_str());
        expect(hand.cards.size() == 5, "five cards");
        expect(hand.element_size.value_or(0) == 168, "element size");
        expect(hand.hand_offset.value_or(-1) == 0x50, "hand offset");
        expect(hand.card_offset.value_or(-1) == 0, "card offset");
        expect(hand.guid_offset.value_or(-1) == 132, "guid offset");
        expect(hand.cards[0].card_id == "BikeStation", "first card name");
        expect(hand.cards[4].card_id == "StreetStall", "last card name");
        expect(hand.cards[0].array_index == 0 && hand.cards[4].array_index == 4, "array order");
        expect(hand.cards[0].instance_id.size() == 32, "guid width");
        expect(hand.cards[0].instance_id != hand.cards[0].instance_payload, "word order differs from payload");
        expect(hand.cards[2].selected.value_or(false), "selected flag");
        expect(!hand.cards[0].selected.value_or(true), "unselected flag");
        expect(hand.cards[1].shop_final_price.value_or(-1) == 8, "price");
        expect(hand.fields_read.size() == 2, "two dynamic fields");

        // The schema dump must enumerate the same chain the reader walks.
        {
            std::vector<std::string> class_fields;
            std::string why;
            const auto ok = walker.ForEachField(fixture.image.address(fixture.class_object), 64,
                [&](std::uintptr_t, const std::string& name, const std::string& type,
                    std::int32_t offset, std::int32_t, std::uint32_t) {
                    class_fields.push_back(name + ":" + type + ":" + std::to_string(offset));
                }, why);
            expect(ok, why.c_str());
            expect(class_fields.size() == 1 && class_fields[0] == "HandCards:ArrayProperty:80",
                   "class field enumeration");
            std::vector<std::string> element_fields;
            const auto element_ok = walker.ForEachField(fixture.image.address(fixture.element_struct), 64,
                [&](std::uintptr_t, const std::string& name, const std::string& type,
                    std::int32_t offset, std::int32_t, std::uint32_t) {
                    element_fields.push_back(name + ":" + type + ":" + std::to_string(offset));
                }, why);
            expect(element_ok, why.c_str());
            expect(element_fields.size() == 4 &&
                   element_fields[0] == "CardID:NameProperty:0" &&
                   element_fields[1] == "InstanceID:StructProperty:132" &&
                   element_fields[2] == "ShopFinalPrice:IntProperty:64",
                   "element field enumeration");
        }

        // A stale serial must not be mistaken for a changed object graph.
        auto stale = hand_collector::ReadHand(walker, registry, Fixture::kIndex, Fixture::kSerial + 1);
        expect(stale.state == "candidate_changed", "stale serial");
        expect(stale.reason == "stale_object_serial", "stale serial reason");

        // An index outside the registry is rejected before any slot read.
        auto missing = hand_collector::ReadHand(walker, registry, registry.count, Fixture::kSerial);
        expect(missing.reason == "object_index_out_of_range", "index bound");
    }

    {
        // Without the dynamic fields the reader still succeeds and reports only
        // the identity fields it actually exported.
        Fixture fixture(false);
        auto walker = fixture.walker();
        hand_collector::Registry registry;
        std::string reason;
        expect(walker.OpenRegistry(fixture.instruction_address, registry, reason), "open registry");
        const auto hand = hand_collector::ReadHand(walker, registry, Fixture::kIndex, Fixture::kSerial);
        expect(hand.state == "success", hand.reason.c_str());
        expect(hand.fields_read.empty(), "no dynamic fields");
        expect(!hand.cards[0].selected.has_value() && !hand.cards[0].shop_final_price.has_value(),
               "absent attributes stay absent");
    }

    {
        // A component whose element size is not the installed build's must fail
        // loudly instead of reading garbage.
        Fixture fixture;
        fixture.image.put<std::int32_t>(fixture.inner_field + 52, 160);
        auto walker = fixture.walker();
        hand_collector::Registry registry;
        std::string reason;
        expect(walker.OpenRegistry(fixture.instruction_address, registry, reason), "open registry");
        const auto hand = hand_collector::ReadHand(walker, registry, Fixture::kIndex, Fixture::kSerial);
        expect(hand.state == "hand_property_schema_mismatch", "element size mismatch");
        expect(hand.reason == "hand_element_size_160", "element size reason");
    }

    for (const int count : {34, 70}) {
        Fixture fixture;
        fixture.set_strategy_rack(count);
        AnomalyCoreServiceV1 core{};
        core.user = &fixture;
        core.read_memory = [](void* user, std::uintptr_t address, AnomalyMutableByteSpanV1 span) {
            const auto status = Fixture::read(user, address, span.data, span.size)
                ? ANOMALY_STATUS_V1_OK : ANOMALY_STATUS_V1_NOT_FOUND;
            return AnomalyStatusV1{static_cast<std::uint32_t>(status)};
        };
        Collector collector;
        collector.core = &core;
        collector.names = &fixture.names_service;
        std::string reason;
        expect(collector.walker().OpenRegistry(fixture.instruction_address, collector.registry, reason), "open rack fixture");
        const auto snapshot = collector.snapshot_json(Fixture::kIndex, Fixture::kSerial);
        const auto summary_start = snapshot.find("\"Jokers\":[");
        const auto detail_start = snapshot.find("\"JokersDetail\":[");
        expect(summary_start != std::string::npos && detail_start != std::string::npos, "both rack arrays published");
        const auto summary = snapshot.substr(summary_start, detail_start - summary_start);
        const auto detail = snapshot.substr(detail_start);
        const auto tail_slot = "\"SlotIndex\":" + std::to_string(count - 1);
        expect(summary.find(tail_slot) != std::string::npos, "last rack slot in summary");
        expect(detail.find(tail_slot + ",\"PermanentMultBonus\":" + std::to_string(count - 1) + ".5") !=
               std::string::npos, "last slot and growth bonus in detail");
        expect(detail.find("\"AttachEffects\":[2]") != std::string::npos, "rack card attach effects");
        expect(snapshot.find("\"array_counts\":{\"Jokers\":" + std::to_string(count)) != std::string::npos,
               "engine rack count published");
    }

    std::printf("collector walk: all assertions passed\n");
    return 0;
}
