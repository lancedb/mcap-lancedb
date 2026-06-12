"""Decoder dispatch for MCAP message payloads.

Maps `(message_encoding, schema.encoding)` to a `bytes -> Python object`
decoder:

- `(cdr, ros2msg)`     -> `mcap_ros2.decoder.DecoderFactory`
- `(ros1, ros1msg)`    -> `mcap_ros1.decoder.DecoderFactory`
- `(protobuf, protobuf)` -> `mcap_protobuf.decoder.DecoderFactory`
- `(json, jsonschema)` -> stdlib `json.loads`
- anything else        -> `None` (caller falls through to raw_payload).

The protobuf path is required by the demo's reference dataset
(Foxglove nuScenes scene-0061 is overwhelmingly foxglove_msgs/protobuf
— see Day 3's `tests/test_scene0061.py`); the ros2 path stays for the
synthesized `tiny.mcap` fixture and any prospect MCAP that still
emits sensor_msgs/*; the ros1 path unblocks pre-ROS2 recordings (still
common — most rosbag->mcap conversions preserve the `ros1` wire format).
All factories are lazy-instantiated on first lookup so the module loads
cleanly when an extra isn't installed.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

DecoderFn = Callable[[bytes], Any]
"""Function: payload bytes -> decoded Python object."""

ROS1_KEY = ("ros1", "ros1msg")
ROS2_KEY = ("cdr", "ros2msg")
PROTOBUF_KEY = ("protobuf", "protobuf")
JSON_KEY = ("json", "jsonschema")


class DecoderRegistry:
    """Returns a decoder fn for a `(message_encoding, schema)` pair, or None.

    A `None` return signals "no decoder registered" — the caller stores
    the message as raw bytes in the `raw_payload` column and records the
    `message_encoding` in `raw_encoding`.
    """

    def __init__(self) -> None:
        self._ros1_factory: Any | None = None
        self._ros2_factory: Any | None = None
        self._protobuf_factory: Any | None = None
        self._extras: dict[tuple[str, str], Callable[[Any], DecoderFn | None]] = {}

    @classmethod
    def default(cls) -> DecoderRegistry:
        """Registry with the demo's three default encodings enabled."""
        return cls()

    def register(
        self,
        message_encoding: str,
        schema_encoding: str,
        factory: Callable[[Any], DecoderFn | None],
    ) -> None:
        """Register an extra encoding pair.

        `factory(schema) -> DecoderFn | None` lets the decoder bind to
        the specific schema at lookup time (mirrors how mcap_ros2 caches
        per-schema-id decoders).
        """
        self._extras[(message_encoding, schema_encoding)] = factory

    def decoder_for(self, message_encoding: str, schema: Any | None) -> DecoderFn | None:
        if schema is None:
            return None
        key = (message_encoding, schema.encoding)
        if key == ROS2_KEY:
            return self._ros2_decoder(message_encoding, schema)
        if key == ROS1_KEY:
            return self._ros1_decoder(message_encoding, schema)
        if key == PROTOBUF_KEY:
            return self._protobuf_decoder(message_encoding, schema)
        if key == JSON_KEY:
            return _json_decoder
        factory = self._extras.get(key)
        if factory is None:
            return None
        return factory(schema)

    def _ros1_decoder(self, message_encoding: str, schema: Any) -> DecoderFn | None:
        if self._ros1_factory is None:
            from mcap_ros1.decoder import DecoderFactory

            self._ros1_factory = DecoderFactory()
        return self._ros1_factory.decoder_for(message_encoding, schema)

    def _ros2_decoder(self, message_encoding: str, schema: Any) -> DecoderFn | None:
        if self._ros2_factory is None:
            from mcap_ros2.decoder import DecoderFactory

            self._ros2_factory = DecoderFactory()
        return self._ros2_factory.decoder_for(message_encoding, schema)

    def _protobuf_decoder(self, message_encoding: str, schema: Any) -> DecoderFn | None:
        if self._protobuf_factory is None:
            from mcap_protobuf.decoder import DecoderFactory

            self._protobuf_factory = DecoderFactory()
        return self._protobuf_factory.decoder_for(message_encoding, schema)


def _json_decoder(data: bytes) -> Any:
    return json.loads(data.decode("utf-8"))


__all__ = ["DecoderRegistry", "DecoderFn", "ROS1_KEY", "ROS2_KEY", "PROTOBUF_KEY", "JSON_KEY"]
