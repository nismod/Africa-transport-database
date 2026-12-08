// Split OSM road ways at shared nodes into a routable edge/node topology.
//
// Reproduces scripts/preprocess/osm_road_network.py (pyosmium + snkit):
// - every way with a highway tag counts its node references; a node referenced
//   more than once (by two ways, or twice by one way) is shared;
// - each way with at least two nodes and non-zero extent is cut at every
//   interior shared node; way ends are always nodes;
// - pieces of zero geodesic length are dropped, the rest numbered 0, 1, ...
//   along the way: edge id road_w<way>_<n>, end nodes road_n<ref>;
// - tags and derived attributes as in the Python script.
//
// Country codes (from_iso_a3/to_iso_a3, iso_a3) are written as nulls; the
// Python step scripts/preprocess/road_topology_countries.py fills and sorts.
//
// Usage: road_topology <roads.osm.pbf> <edges.parquet> <nodes.parquet>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <memory>
#include <optional>
#include <parallel/algorithm>
#include <stdexcept>
#include <string>
#include <unordered_set>
#include <vector>

#include <osmium/handler.hpp>
#include <osmium/handler/node_locations_for_ways.hpp>
#include <osmium/index/map/flex_mem.hpp>
#include <osmium/io/pbf_input.hpp>
#include <osmium/osm/way.hpp>
#include <osmium/visitor.hpp>

#include <arrow/api.h>
#include <arrow/io/file.h>
#include <parquet/arrow/writer.h>
#include <parquet/properties.h>

#include <geodesic.h>
#include <proj.h>

namespace {

constexpr int64_t kBatchRows = 1'000'000;

void check(const arrow::Status& status) {
    if (!status.ok()) throw std::runtime_error(status.ToString());
}

template <typename T>
T check(arrow::Result<T> result) {
    if (!result.ok()) throw std::runtime_error(result.status().ToString());
    return std::move(result).ValueOrDie();
}

double seconds_since(std::chrono::steady_clock::time_point start) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
}

// --- GeoParquet ------------------------------------------------------------

std::string crs_projjson() {
    PJ_CONTEXT* context = proj_context_create();
    PJ* crs = proj_create(context, "EPSG:4326");
    std::string json;
    if (crs) {
        const char* text = proj_as_projjson(context, crs, nullptr);
        if (text) json = text;
        proj_destroy(crs);
    }
    proj_context_destroy(context);
    return json;
}

std::shared_ptr<arrow::KeyValueMetadata> geo_metadata(const std::string& geometry_type) {
    std::string crs = crs_projjson();
    std::string geo = R"({"version": "1.0.0", "primary_column": "geometry", "columns": {"geometry": {"encoding": "WKB", "geometry_types": [")" +
                      geometry_type + "\"]";
    if (!crs.empty()) geo += ", \"crs\": " + crs;
    geo += "}}}";
    return arrow::key_value_metadata({"geo"}, {geo});
}

void append_double(std::string& out, double value) {
    char bytes[8];
    std::memcpy(bytes, &value, 8);  // little-endian host
    out.append(bytes, 8);
}

void append_uint32(std::string& out, uint32_t value) {
    char bytes[4];
    std::memcpy(bytes, &value, 4);
    out.append(bytes, 4);
}

std::string point_wkb(double x, double y) {
    std::string out;
    out.reserve(21);
    out.push_back(1);
    append_uint32(out, 1);
    append_double(out, x);
    append_double(out, y);
    return out;
}

std::string line_wkb(const double* x, const double* y, size_t n) {
    std::string out;
    out.reserve(9 + 16 * n);
    out.push_back(1);
    append_uint32(out, 2);
    append_uint32(out, static_cast<uint32_t>(n));
    for (size_t i = 0; i < n; ++i) {
        append_double(out, x[i]);
        append_double(out, y[i]);
    }
    return out;
}

std::unique_ptr<parquet::arrow::FileWriter> open_writer(const std::string& path,
                                                        const std::shared_ptr<arrow::Schema>& schema) {
    auto file = check(arrow::io::FileOutputStream::Open(path));
    auto properties = parquet::WriterProperties::Builder()
                          .compression(parquet::Compression::ZSTD)
                          ->max_row_group_length(kBatchRows)
                          ->build();
    auto arrow_properties = parquet::ArrowWriterProperties::Builder().store_schema()->build();
    return check(parquet::arrow::FileWriter::Open(*schema, arrow::default_memory_pool(), file, properties,
                                                  arrow_properties));
}

// --- Attributes, as in osm_road_network.py ---------------------------------

bool is_space(unsigned char c) { return c == ' ' || (c >= '\t' && c <= '\r'); }

// Python int(text): optional whitespace and sign, digits with single
// underscores between them. Returns nullopt on ValueError. Values beyond
// int64 are clamped (callers only compare with 1 and 2**31 - 1).
std::optional<int64_t> python_int(const char* text) {
    std::string s(text);
    size_t a = 0, b = s.size();
    while (a < b && is_space(s[a])) ++a;
    while (b > a && is_space(s[b - 1])) --b;
    if (a == b) return std::nullopt;
    bool negative = false;
    if (s[a] == '+' || s[a] == '-') {
        negative = s[a] == '-';
        ++a;
    }
    if (a == b || !std::isdigit(static_cast<unsigned char>(s[a])) ||
        !std::isdigit(static_cast<unsigned char>(s[b - 1])))
        return std::nullopt;
    int64_t value = 0;
    bool big = false;
    for (size_t i = a; i < b; ++i) {
        unsigned char c = s[i];
        if (c == '_') {
            if (!std::isdigit(static_cast<unsigned char>(s[i + 1]))) return std::nullopt;
            continue;
        }
        if (!std::isdigit(c)) return std::nullopt;
        if (value > (INT64_MAX - 9) / 10) big = true;
        if (!big) value = value * 10 + (c - '0');
    }
    if (big) value = INT64_MAX;
    return negative ? -value : value;
}

constexpr int64_t MAX_LANES = 8;

struct Attributes {
    std::string highway;
    const char* surface;
    const char* bridge;
    const char* maxspeed;
    const char* lanes_tag;
    bool is_bridge;
    bool paved;
    std::string material;
    int32_t lanes;
    const char* asset_type;
};

// OSM surface values counted as paved: HeiGIT's paved grouping (as in
// scripts/preprocess/road_surface_comparison.py). Every other tagged value is unpaved.
const std::unordered_set<std::string> PAVED_SURFACES = {
    "paved", "asphalt", "chipseal", "concrete", "concrete:lanes", "concrete:plates",
    "paving_stones", "paving_stones:lanes", "grass_paver", "sett", "unhewn_cobblestone",
    "cobblestone", "bricks", "metal", "metal_grid", "wood", "stepping_stones", "rubber",
    "tiles",
};

Attributes attributes(const osmium::TagList& tags) {
    Attributes out;
    out.highway = tags["highway"];
    if (out.highway.size() >= 5 && out.highway.compare(out.highway.size() - 5, 5, "_link") == 0)
        out.highway.resize(out.highway.size() - 5);
    out.surface = tags["surface"];
    out.bridge = tags["bridge"];
    out.maxspeed = tags["maxspeed"];
    out.lanes_tag = tags["lanes"];
    const bool major = out.highway == "motorway" || out.highway == "trunk" || out.highway == "primary";
    const bool has_surface = out.surface && *out.surface;
    const std::string surface = out.surface ? out.surface : "";
    out.paved = (has_surface && PAVED_SURFACES.count(surface)) || (!has_surface && major);
    const int32_t default_lanes = major ? 2 : 1;
    auto parsed = python_int(out.lanes_tag ? out.lanes_tag : "");
    if (!parsed) {
        out.lanes = default_lanes;
    } else {
        int64_t lanes = std::max<int64_t>(1, *parsed);
        // More than 8 lanes is a tagging error (e.g. a lane count summed
        // over a junction): use the class default.
        out.lanes = lanes > MAX_LANES ? default_lanes : static_cast<int32_t>(lanes);
    }
    if (out.paved && (!out.surface || surface == "paved"))
        out.material = "asphalt";
    else if (surface == "unpaved")
        out.material = "gravel";  // unspecified unpaved surface, priced as gravel
    else
        out.material = has_surface ? surface : "gravel";
    out.is_bridge = out.bridge && std::strcmp(out.bridge, "yes") == 0;
    out.asset_type = out.is_bridge ? "road_bridge" : (out.paved ? "road_paved" : "road_unpaved");
    return out;
}

// --- Pass 1: shared node references ----------------------------------------

std::vector<int64_t> shared_references(const std::string& path) {
    std::vector<int64_t> refs;
    osmium::io::Reader reader{path, osmium::osm_entity_bits::way};
    while (osmium::memory::Buffer buffer = reader.read()) {
        for (const auto& way : buffer.select<osmium::Way>()) {
            if (!way.tags()["highway"]) continue;
            for (const auto& node : way.nodes()) refs.push_back(node.ref());
        }
    }
    reader.close();
    __gnu_parallel::sort(refs.begin(), refs.end());
    std::vector<int64_t> shared;
    for (size_t i = 1; i < refs.size(); ++i) {
        if (refs[i] == refs[i - 1] && (shared.empty() || shared.back() != refs[i])) shared.push_back(refs[i]);
    }
    std::cerr << "Counted " << refs.size() << " references; " << shared.size() << " shared nodes\n";
    return shared;
}

// --- Pass 2: edges ---------------------------------------------------------

struct NodeRecord {
    int64_t ref;
    double x, y;
};

class EdgeWriter : public osmium::handler::Handler {
public:
    EdgeWriter(const std::vector<int64_t>& shared, const std::string& path) : shared_(shared) {
        geod_init(&geod_, 6378137, 1 / 298.257223563);
        auto string = arrow::utf8();
        schema_ = arrow::schema(
            {arrow::field("id", string), arrow::field("from_id", string), arrow::field("to_id", string),
             arrow::field("osm_way_id", arrow::int64()), arrow::field("segment_id", arrow::int32()),
             arrow::field("from_iso_a3", string), arrow::field("to_iso_a3", string),
             arrow::field("tag_highway", string), arrow::field("tag_surface", string),
             arrow::field("tag_bridge", string), arrow::field("tag_maxspeed", string),
             arrow::field("tag_lanes", string), arrow::field("bridge", arrow::boolean()),
             arrow::field("paved", arrow::boolean()), arrow::field("material", string),
             arrow::field("lanes", arrow::int32()), arrow::field("asset_type", string),
             arrow::field("length_m", arrow::float64()), arrow::field("geometry", arrow::binary())},
            geo_metadata("LineString"));
        writer_ = open_writer(path, schema_);
    }

    void way(const osmium::Way& way) {
        if (!way.tags()["highway"]) return;
        const auto& nodes = way.nodes();
        const size_t n = nodes.size();
        if (n < 2) return;
        x_.resize(n);
        y_.resize(n);
        refs_.resize(n);
        bool extent = false;
        for (size_t i = 0; i < n; ++i) {
            const auto& location = nodes[i].location();
            if (!location.valid()) throw std::runtime_error("way " + std::to_string(way.id()) + " has a node without a location");
            x_[i] = location.lon();
            y_[i] = location.lat();
            refs_[i] = nodes[i].ref();
            if (x_[i] != x_[0] || y_[i] != y_[0]) extent = true;
        }
        ++ways_;
        if (!extent) return;  // Python: zero total measure
        const Attributes tags = attributes(way.tags());
        int32_t segment = 0;
        size_t start = 0;
        for (size_t i = 1; i < n; ++i) {
            if (i < n - 1 && !std::binary_search(shared_.begin(), shared_.end(), refs_[i])) continue;
            double length = 0;
            for (size_t k = start; k < i; ++k) {
                double distance;
                geod_inverse(&geod_, y_[k], x_[k], y_[k + 1], x_[k + 1], &distance, nullptr, nullptr);
                length += distance;
            }
            if (length > 0) {
                add_edge(way.id(), segment++, start, i, length, tags);
            }
            start = i;
        }
    }

    void finish() {
        write_batch();
        check(writer_->Close());
        std::cerr << "Read " << ways_ << " ways; wrote " << edges_ << " edges\n";
    }

    std::vector<NodeRecord>& nodes() { return nodes_; }

private:
    void add_edge(int64_t way, int32_t segment, size_t a, size_t b, double length, const Attributes& tags) {
        const std::string from = "road_n" + std::to_string(refs_[a]);
        const std::string to = "road_n" + std::to_string(refs_[b]);
        check(id_.Append("road_w" + std::to_string(way) + "_" + std::to_string(segment)));
        check(from_.Append(from));
        check(to_.Append(to));
        check(way_.Append(way));
        check(segment_.Append(segment));
        check(from_iso_.AppendNull());
        check(to_iso_.AppendNull());
        check(highway_.Append(tags.highway));
        append_optional(surface_, tags.surface);
        append_optional(bridge_tag_, tags.bridge);
        append_optional(maxspeed_, tags.maxspeed);
        append_optional(lanes_tag_, tags.lanes_tag);
        check(bridge_.Append(tags.is_bridge));
        check(paved_.Append(tags.paved));
        check(material_.Append(tags.material));
        check(lanes_.Append(tags.lanes));
        check(asset_.Append(tags.asset_type));
        check(length_.Append(length));
        // As snkit: a piece that starts at a cut does not repeat the cut
        // point when the next vertices lie exactly on it.
        size_t first = a;
        if (a > 0) {
            while (first + 1 < b && x_[first + 1] == x_[a] && y_[first + 1] == y_[a]) ++first;
        }
        line_x_.assign(1, x_[a]);
        line_y_.assign(1, y_[a]);
        line_x_.insert(line_x_.end(), x_.begin() + first + 1, x_.begin() + b + 1);
        line_y_.insert(line_y_.end(), y_.begin() + first + 1, y_.begin() + b + 1);
        check(geometry_.Append(line_wkb(line_x_.data(), line_y_.data(), line_x_.size())));
        nodes_.push_back({refs_[a], x_[a], y_[a]});
        nodes_.push_back({refs_[b], x_[b], y_[b]});
        ++edges_;
        if (++rows_ >= kBatchRows) write_batch();
    }

    static void append_optional(arrow::StringBuilder& builder, const char* value) {
        check(value ? builder.Append(value) : builder.AppendNull());
    }

    void write_batch() {
        if (!rows_) return;
        std::vector<std::shared_ptr<arrow::Array>> columns;
        arrow::ArrayBuilder* builders[] = {&id_,       &from_,     &to_,        &way_,      &segment_,
                                           &from_iso_, &to_iso_,   &highway_,   &surface_,  &bridge_tag_,
                                           &maxspeed_, &lanes_tag_, &bridge_,   &paved_,    &material_,
                                           &lanes_,    &asset_,    &length_,    &geometry_};
        for (auto* builder : builders) columns.push_back(check(builder->Finish()));
        check(writer_->WriteTable(*arrow::Table::Make(schema_, columns), kBatchRows));
        rows_ = 0;
        std::cerr << "Wrote " << edges_ << " edges\n";
    }


    const std::vector<int64_t>& shared_;
    geod_geodesic geod_;
    std::shared_ptr<arrow::Schema> schema_;
    std::unique_ptr<parquet::arrow::FileWriter> writer_;
    std::vector<double> x_, y_, line_x_, line_y_;
    std::vector<int64_t> refs_;
    std::vector<NodeRecord> nodes_;
    int64_t ways_ = 0, edges_ = 0, rows_ = 0;
    arrow::StringBuilder id_, from_, to_, from_iso_, to_iso_, highway_, surface_, bridge_tag_, maxspeed_,
        lanes_tag_, material_, asset_;
    arrow::Int64Builder way_;
    arrow::Int32Builder segment_, lanes_;
    arrow::BooleanBuilder bridge_, paved_;
    arrow::DoubleBuilder length_;
    arrow::BinaryBuilder geometry_;
};

void write_nodes(std::vector<NodeRecord>& nodes, const std::string& path) {
    __gnu_parallel::sort(nodes.begin(), nodes.end(),
                         [](const NodeRecord& a, const NodeRecord& b) { return a.ref < b.ref; });
    nodes.erase(std::unique(nodes.begin(), nodes.end(),
                            [](const NodeRecord& a, const NodeRecord& b) { return a.ref == b.ref; }),
                nodes.end());
    auto schema = arrow::schema({arrow::field("id", arrow::utf8()), arrow::field("iso_a3", arrow::utf8()),
                                 arrow::field("geometry", arrow::binary())},
                                geo_metadata("Point"));
    auto writer = open_writer(path, schema);
    for (size_t start = 0; start < nodes.size(); start += kBatchRows) {
        const size_t end = std::min(nodes.size(), start + static_cast<size_t>(kBatchRows));
        arrow::StringBuilder id, iso;
        arrow::BinaryBuilder geometry;
        for (size_t i = start; i < end; ++i) {
            check(id.Append("road_n" + std::to_string(nodes[i].ref)));
            check(iso.AppendNull());
            check(geometry.Append(point_wkb(nodes[i].x, nodes[i].y)));
        }
        std::vector<std::shared_ptr<arrow::Array>> columns = {check(id.Finish()), check(iso.Finish()),
                                                              check(geometry.Finish())};
        check(writer->WriteTable(*arrow::Table::Make(schema, columns), kBatchRows));
    }
    check(writer->Close());
    std::cerr << "Wrote " << nodes.size() << " nodes\n";
}

}  // namespace

int main(int argc, char* argv[]) {
    if (argc != 4) {
        std::cerr << "Usage: " << argv[0] << " ROADS.osm.pbf EDGES.parquet NODES.parquet\n";
        return 2;
    }
    try {
        const auto start = std::chrono::steady_clock::now();
        const std::vector<int64_t> shared = shared_references(argv[1]);
        std::cerr << "Shared references in " << seconds_since(start) << " s\n";

        using Index = osmium::index::map::FlexMem<osmium::unsigned_object_id_type, osmium::Location>;
        Index index;
        osmium::handler::NodeLocationsForWays<Index> locations{index};
        locations.ignore_errors();  // checked per way
        EdgeWriter edges{shared, argv[2]};
        osmium::io::Reader reader{argv[1], osmium::osm_entity_bits::node | osmium::osm_entity_bits::way};
        osmium::apply(reader, locations, edges);
        reader.close();
        edges.finish();
        std::cerr << "Edges in " << seconds_since(start) << " s\n";
        write_nodes(edges.nodes(), argv[3]);
        std::cerr << "Done in " << seconds_since(start) << " s\n";
    } catch (const std::exception& error) {
        std::cerr << "Error: " << error.what() << "\n";
        return 1;
    }
    return 0;
}
