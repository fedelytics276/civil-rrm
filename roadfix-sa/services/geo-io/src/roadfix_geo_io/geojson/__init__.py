"""Geo_Parser and Geo_Printer: GeoJSON (RFC 7946, WGS84) exchange of Road_Segments and
Geographic_Unit boundaries (Requirement 7)."""

from roadfix_geo_io.geojson.export import (
    ExportKind,
    ExportScope,
    ExportScopeNotFound,
    export_geojson,
    select_boundaries,
    select_road_segments,
)
from roadfix_geo_io.geojson.models import (
    MAX_FEATURES,
    MAX_FILE_BYTES,
    MAX_LISTED_FAILURES,
    FeatureFailure,
    FeatureProblem,
    GeoFailureCode,
    GeoFeaturesRejected,
    GeoFileInvalid,
    GeoImportRejected,
    GeoLimit,
    GeoLimitExceeded,
    RoadSegmentRecord,
)
from roadfix_geo_io.geojson.parser import GeoParseResult, check_feature_count, check_file_size, parse_geojson
from roadfix_geo_io.geojson.printer import boundary_feature, dump_geojson, print_geojson, road_segment_feature

__all__ = [
    "MAX_FEATURES",
    "MAX_FILE_BYTES",
    "MAX_LISTED_FAILURES",
    "ExportKind",
    "ExportScope",
    "ExportScopeNotFound",
    "FeatureFailure",
    "FeatureProblem",
    "GeoFailureCode",
    "GeoFeaturesRejected",
    "GeoFileInvalid",
    "GeoImportRejected",
    "GeoLimit",
    "GeoLimitExceeded",
    "GeoParseResult",
    "RoadSegmentRecord",
    "boundary_feature",
    "check_feature_count",
    "check_file_size",
    "dump_geojson",
    "export_geojson",
    "parse_geojson",
    "print_geojson",
    "road_segment_feature",
    "select_boundaries",
    "select_road_segments",
]
