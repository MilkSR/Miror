"""Reference codec for the catalog-independent Miror Sigil identity format.

The module is deliberately dependency-free and mirrors operations that are practical in
Kotlin common code: a 32-bit arithmetic coder, gamma/Rice integers, and a sequential
subset coder.  It never uses catalog ranks, release dates, hashes, or persisted
allocations.  A card's semantic identity is always its exact ``card_id``.

Envelope (all integers are canonical unsigned LEB128)::

    "MS" | envelopeVersion=1 | shareType=1
    schemaVersion | catalogAssetVersion | coreLength | core
    extensionCount | (extensionId | extensionLength | extensionBytes)*

Extension IDs are strictly increasing, unique, and non-zero.  This envelope has no
checksum: ``SigilCodeCodec`` owns the one outer CRC32.

Core bitstream, in order:

1. one ``hasGenericLane`` bit: ``0`` means every identity is groupable; ``1`` means
   grouped identities are followed by a generic full-ID exception lane;
2. gamma(totalIdentityCount + 1);
3. when ``hasGenericLane`` is set, positive gamma(genericIdentityCount), with
   ``groupedIdentityCount = total - generic``;
4. grouped identity section (present structurally even when its count is zero):
   - gamma(setCount + 1);
   - sorted set dictionary: adaptive LCP + adaptive class-coded remainder;
   - positive per-set count composition when grouped identities exist;
   - gamma(prefixCount + 1);
   - sorted suffix-prefix dictionary: adaptive LCP + adaptive remainder;
   - per set: adaptive literal-presence, optional gamma(literalCount), adaptive
     run-count, adaptive run-prefix indexes, and (when needed) a positive run-count
     composition;
   - per numeric run: Rice-6(number + 1) for the first number, Rice-4(delta) later,
     adaptive padding flag, and gamma(extra decimal width) when padded;
   - exact UTF-8 literal suffixes;
5. when the generic-lane bit is set, exactly ``genericIdentityCount`` sorted exact
   UTF-8 card IDs follow the grouped identities.  They are front-coded as
   gamma(LCP + 1), gamma(remainderLength + 1), then remainder bytes through one
   shared adaptive 256-symbol model;

6. common physical-entry section, ordered as grouped IDs then generic IDs:
   - multiple-rows-per-identity bit and optional positive row-count composition;
   - adaptive printing column with exact UTF-8 escape;
   - adaptive condition column with exact UTF-8 escape;
   - sparse first-edition positions;
   - sparse graded positions, optional grade scores;
   - sparse non-one quantities and values;
   - sparse tag positions and exact UTF-8 tags.

Sparse position sets and positive compositions use the sequential
remaining-slots/remaining-selected arithmetic subset coder.  There is no BigInteger
combinadic state.  The arithmetic stream ends after the final tag.
"""

from __future__ import annotations

import collections
from dataclasses import dataclass
import re
from typing import Iterable, Mapping, Sequence


MAGIC = b"MS"
ENVELOPE_VERSION = 1
SHARE_TYPE_COLLECTION = 1

PROFILE_GROUPED = 0
PROFILE_GROUPED_WITH_GENERIC = 1

MAX_ENVELOPE_BYTES = 4 * 1024 * 1024
MAX_CORE_BYTES = 2 * 1024 * 1024
MAX_EXTENSION_COUNT = 256
MAX_EXTENSION_BYTES = 1024 * 1024
MAX_SCHEMA_VERSION = 0x7FFFFFFF
MAX_CATALOG_ASSET_VERSION = 0x7FFFFFFF
MAX_SET_COUNT = 4096
# Repeated owned copies aggregate into quantity, so this bounds distinct physical
# variants rather than collection size. It must stay in step with the Kotlin decoder.
MAX_ROW_COUNT = 65_535
MAX_IDENTITY_COUNT = MAX_ROW_COUNT
MAX_PREFIX_COUNT = 4096
MAX_RUN_COUNT = 4096
MAX_STRING_BYTES = 64 * 1024
MAX_NUMERIC_DIGITS = 10
MAX_TAGS_PER_ENTRY = 1024
MAX_TOTAL_TAGS = 100_000
MAX_QUANTITY = 0x7FFFFFFF
MAX_CARD_NUMBER = 0x7FFFFFFF
MAX_GRADE_TENTHS = 100
MAX_RICE_QUOTIENT = 1_000_000
MAX_TOTAL_IDENTITY_CHARS = 4_000_000

SET_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz."
SET_CHARACTERS = frozenset(SET_ALPHABET)
NUMERIC_SUFFIX = re.compile(r"^([A-Za-z]*)([0-9]+)$")

PRINTING_VALUES = ("Standard", "Holo", "Rev Holo", "Reverse Holo")
CONDITION_VALUES = ("NM", "LP", "MP", "HP", "DMG", None)


class SigilIdentityCodecError(ValueError):
    """Raised for malformed, unsupported, or resource-exceeding payloads."""


@dataclass(frozen=True)
class PhysicalEntry:
    card_id: str
    quantity: int = 1
    printing_type: str = "Standard"
    is_first_edition: bool = False
    is_graded: bool = False
    grade_score_tenths: int | None = None
    raw_condition: str | None = "NM"
    variant_tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.card_id or self.card_id.isspace():
            raise SigilIdentityCodecError("card_id must not be blank")
        if len(self.card_id.encode("utf-8")) > MAX_STRING_BYTES:
            raise SigilIdentityCodecError("card_id exceeds its UTF-8 byte bound")
        if self.quantity <= 0 or self.quantity > MAX_QUANTITY:
            raise SigilIdentityCodecError("quantity is outside the supported range")
        if (
            self.grade_score_tenths is not None
            and not 0 <= self.grade_score_tenths <= MAX_GRADE_TENTHS
        ):
            raise SigilIdentityCodecError("grade_score_tenths is outside 0..100")
        if not self.is_graded and self.grade_score_tenths is not None:
            raise SigilIdentityCodecError(
                "grade_score_tenths requires is_graded=True"
            )


@dataclass(frozen=True)
class ShareMetadata:
    schema_version: int
    catalog_asset_version: int

    def __post_init__(self) -> None:
        if not 0 <= self.schema_version <= MAX_SCHEMA_VERSION:
            raise SigilIdentityCodecError("schema_version is outside the supported range")
        if not 0 <= self.catalog_asset_version <= MAX_CATALOG_ASSET_VERSION:
            raise SigilIdentityCodecError(
                "catalog_asset_version is outside the supported range"
            )


@dataclass(frozen=True)
class DecodedShare:
    metadata: ShareMetadata
    entries: tuple[PhysicalEntry, ...]
    extensions: tuple[tuple[int, bytes], ...] = ()
    profile: int = PROFILE_GROUPED


def _utf8_key(value: str) -> bytes:
    return value.encode("utf-8")


def _entry_key(entry: PhysicalEntry) -> tuple:
    return (
        _utf8_key(entry.card_id),
        _utf8_key(entry.printing_type),
        entry.is_first_edition,
        entry.is_graded,
        -1 if entry.grade_score_tenths is None else entry.grade_score_tenths,
        (
            (0, b"")
            if entry.raw_condition is None
            else (1, _utf8_key(entry.raw_condition))
        ),
        tuple(_utf8_key(tag) for tag in entry.variant_tags),
        entry.quantity,
    )


def normalize_entries(entries: Iterable[PhysicalEntry]) -> tuple[PhysicalEntry, ...]:
    """Aggregate identical physical entries and return deterministic wire order."""

    quantities: collections.Counter[tuple] = collections.Counter()
    representative: dict[tuple, PhysicalEntry] = {}
    for entry in entries:
        tags = tuple(sorted(set(entry.variant_tags), key=_utf8_key))
        key = (
            entry.card_id,
            entry.printing_type,
            entry.is_first_edition,
            entry.is_graded,
            entry.grade_score_tenths,
            entry.raw_condition,
            tags,
        )
        quantities[key] += entry.quantity
        if quantities[key] > MAX_QUANTITY:
            raise SigilIdentityCodecError("aggregated quantity exceeds the supported range")
        representative[key] = entry

    result = []
    for key, quantity in quantities.items():
        entry = representative[key]
        result.append(
            PhysicalEntry(
                card_id=entry.card_id,
                quantity=quantity,
                printing_type=entry.printing_type,
                is_first_edition=entry.is_first_edition,
                is_graded=entry.is_graded,
                grade_score_tenths=entry.grade_score_tenths,
                raw_condition=entry.raw_condition,
                variant_tags=key[-1],
            )
        )
    if sum(len(entry.variant_tags) for entry in result) > MAX_TOTAL_TAGS:
        raise SigilIdentityCodecError("total variant tag count exceeds its bound")
    return tuple(sorted(result, key=_entry_key))


def _encode_uleb128(value: int) -> bytes:
    if value < 0:
        raise SigilIdentityCodecError("ULEB128 value must be non-negative")
    output = bytearray()
    while value >= 0x80:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


class _ByteCursor:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.position = 0

    @property
    def remaining(self) -> int:
        return len(self.data) - self.position

    def read(self, size: int) -> bytes:
        if size < 0 or size > self.remaining:
            raise SigilIdentityCodecError("unexpected end of envelope")
        result = self.data[self.position : self.position + size]
        self.position += size
        return result

    def read_byte(self) -> int:
        return self.read(1)[0]

    def read_uleb128(self, maximum: int) -> int:
        start = self.position
        value = 0
        shift = 0
        while True:
            if shift > 28:
                raise SigilIdentityCodecError("ULEB128 value is too long")
            byte = self.read_byte()
            value |= (byte & 0x7F) << shift
            if not (byte & 0x80):
                break
            shift += 7
        if value > maximum:
            raise SigilIdentityCodecError("ULEB128 value exceeds its bound")
        encoded = self.data[start : self.position]
        if encoded != _encode_uleb128(value):
            raise SigilIdentityCodecError("ULEB128 value is not canonical")
        return value


class _BitOutput:
    def __init__(self) -> None:
        self.bits: list[int] = []

    def write(self, bit: int) -> None:
        self.bits.append(bit & 1)

    def to_bytes(self) -> bytes:
        result = bytearray((len(self.bits) + 7) // 8)
        for index, bit in enumerate(self.bits):
            if bit:
                result[index >> 3] |= 1 << (7 - (index & 7))
        return bytes(result)


class _BitInput:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.position = 0
        self.padding_reads = 0

    def read(self) -> int:
        if self.position >= len(self.data) * 8:
            # Arithmetic decoding requires zero padding after the final coded bit. Bound
            # the allowance so a truncated stream cannot synthesize unbounded data.
            self.padding_reads += 1
            if self.padding_reads > 64:
                raise SigilIdentityCodecError("arithmetic core is truncated")
            self.position += 1
            return 0
        result = (self.data[self.position >> 3] >> (7 - (self.position & 7))) & 1
        self.position += 1
        return result


class _ArithmeticEncoder:
    STATE_BITS = 32
    FULL = 1 << STATE_BITS
    MASK = FULL - 1
    HALF = FULL >> 1
    QUARTER = HALF >> 1
    THREE_QUARTER = QUARTER * 3

    def __init__(self) -> None:
        self.low = 0
        self.high = self.MASK
        self.pending = 0
        self.output = _BitOutput()

    def encode(self, cumulative_low: int, cumulative_high: int, total: int) -> None:
        if not 0 <= cumulative_low < cumulative_high <= total:
            raise SigilIdentityCodecError("invalid arithmetic interval")
        span = self.high - self.low + 1
        self.high = self.low + (span * cumulative_high // total) - 1
        self.low = self.low + (span * cumulative_low // total)
        while True:
            if self.high < self.HALF:
                self._emit_with_pending(0)
            elif self.low >= self.HALF:
                self._emit_with_pending(1)
                self.low -= self.HALF
                self.high -= self.HALF
            elif self.low >= self.QUARTER and self.high < self.THREE_QUARTER:
                self.pending += 1
                self.low -= self.QUARTER
                self.high -= self.QUARTER
            else:
                break
            self.low = (self.low << 1) & self.MASK
            self.high = ((self.high << 1) & self.MASK) | 1

    def uniform_bit(self, bit: int) -> None:
        self.encode(bit, bit + 1, 2)

    def fixed(self, value: int, width: int) -> None:
        if width < 0 or value < 0 or (width == 0 and value) or value >= (1 << width):
            raise SigilIdentityCodecError("fixed-width value is invalid")
        for shift in range(width - 1, -1, -1):
            self.uniform_bit((value >> shift) & 1)

    def gamma(self, value: int) -> None:
        if value < 1:
            raise SigilIdentityCodecError("gamma value must be positive")
        width = value.bit_length()
        for _ in range(width - 1):
            self.uniform_bit(0)
        self.uniform_bit(1)
        if width > 1:
            self.fixed(value ^ (1 << (width - 1)), width - 1)

    def rice(self, value: int, parameter: int) -> None:
        if value < 1 or not 0 <= parameter <= 30:
            raise SigilIdentityCodecError("Rice value is invalid")
        encoded = value - 1
        quotient = encoded >> parameter
        if quotient > MAX_RICE_QUOTIENT:
            raise SigilIdentityCodecError("Rice quotient exceeds its bound")
        for _ in range(quotient):
            self.uniform_bit(0)
        self.uniform_bit(1)
        if parameter:
            self.fixed(encoded & ((1 << parameter) - 1), parameter)

    def finish(self) -> bytes:
        self.pending += 1
        self._emit_with_pending(0 if self.low < self.QUARTER else 1)
        return self.output.to_bytes()

    def _emit_with_pending(self, bit: int) -> None:
        self.output.write(bit)
        opposite = bit ^ 1
        while self.pending:
            self.output.write(opposite)
            self.pending -= 1


class _ArithmeticDecoder:
    STATE_BITS = _ArithmeticEncoder.STATE_BITS
    MASK = _ArithmeticEncoder.MASK
    HALF = _ArithmeticEncoder.HALF
    QUARTER = _ArithmeticEncoder.QUARTER
    THREE_QUARTER = _ArithmeticEncoder.THREE_QUARTER

    def __init__(self, data: bytes) -> None:
        if not data:
            raise SigilIdentityCodecError("arithmetic core is empty")
        self.input = _BitInput(data)
        self.low = 0
        self.high = self.MASK
        self.code = 0
        for _ in range(self.STATE_BITS):
            self.code = ((self.code << 1) | self.input.read()) & self.MASK

    def scaled_value(self, total: int) -> int:
        if total <= 0:
            raise SigilIdentityCodecError("arithmetic total must be positive")
        span = self.high - self.low + 1
        return ((self.code - self.low + 1) * total - 1) // span

    def consume(self, cumulative_low: int, cumulative_high: int, total: int) -> None:
        if not 0 <= cumulative_low < cumulative_high <= total:
            raise SigilIdentityCodecError("invalid arithmetic interval")
        span = self.high - self.low + 1
        self.high = self.low + (span * cumulative_high // total) - 1
        self.low = self.low + (span * cumulative_low // total)
        while True:
            if self.high < self.HALF:
                pass
            elif self.low >= self.HALF:
                self.low -= self.HALF
                self.high -= self.HALF
                self.code -= self.HALF
            elif self.low >= self.QUARTER and self.high < self.THREE_QUARTER:
                self.low -= self.QUARTER
                self.high -= self.QUARTER
                self.code -= self.QUARTER
            else:
                break
            self.low = (self.low << 1) & self.MASK
            self.high = ((self.high << 1) & self.MASK) | 1
            self.code = ((self.code << 1) & self.MASK) | self.input.read()

    def uniform_bit(self) -> int:
        value = self.scaled_value(2)
        if value not in (0, 1):
            raise SigilIdentityCodecError("invalid uniform bit")
        self.consume(value, value + 1, 2)
        return value

    def fixed(self, width: int) -> int:
        if width < 0 or width > 31:
            raise SigilIdentityCodecError("fixed-width field exceeds its bound")
        result = 0
        for _ in range(width):
            result = (result << 1) | self.uniform_bit()
        return result

    def gamma(self, maximum: int) -> int:
        zeros = 0
        while self.uniform_bit() == 0:
            zeros += 1
            if zeros > 30:
                raise SigilIdentityCodecError("gamma value is too long")
        suffix = self.fixed(zeros) if zeros else 0
        value = (1 << zeros) | suffix
        if value > maximum:
            raise SigilIdentityCodecError("gamma value exceeds its bound")
        return value

    def rice(self, parameter: int, maximum: int) -> int:
        quotient = 0
        maximum_quotient = min(
            MAX_RICE_QUOTIENT,
            ((maximum - 1) >> parameter) + 1,
        )
        while self.uniform_bit() == 0:
            quotient += 1
            if quotient > maximum_quotient:
                raise SigilIdentityCodecError("Rice quotient exceeds its bound")
        remainder = self.fixed(parameter) if parameter else 0
        value = (quotient << parameter) + remainder + 1
        if value > maximum:
            raise SigilIdentityCodecError("Rice value exceeds its bound")
        return value


class _AdaptiveModel:
    def __init__(self, size: int) -> None:
        if size < 1:
            raise SigilIdentityCodecError("adaptive model must have symbols")
        self.counts = [1] * size

    def encode(self, encoder: _ArithmeticEncoder, symbol: int) -> None:
        if not 0 <= symbol < len(self.counts):
            raise SigilIdentityCodecError("adaptive symbol is out of range")
        low = sum(self.counts[:symbol])
        high = low + self.counts[symbol]
        encoder.encode(low, high, sum(self.counts))
        self._increment(symbol)

    def decode(self, decoder: _ArithmeticDecoder) -> int:
        total = sum(self.counts)
        target = decoder.scaled_value(total)
        cumulative = 0
        for symbol, count in enumerate(self.counts):
            if target < cumulative + count:
                decoder.consume(cumulative, cumulative + count, total)
                self._increment(symbol)
                return symbol
            cumulative += count
        raise SigilIdentityCodecError("adaptive symbol is out of range")

    def _increment(self, symbol: int) -> None:
        self.counts[symbol] += 1
        if sum(self.counts) >= 1 << 15:
            self.counts = [(count + 1) // 2 for count in self.counts]


class _SetRemainderCodec:
    LOWER = 0
    DIGIT = 1
    DOT = 2
    END = 3
    START = 4

    def __init__(self) -> None:
        self.class_models = {
            context: _AdaptiveModel(4)
            for context in (self.LOWER, self.DIGIT, self.DOT, self.START)
        }
        self.lower_model = _AdaptiveModel(26)
        self.digit_model = _AdaptiveModel(10)

    def encode(self, encoder: _ArithmeticEncoder, value: str) -> None:
        context = self.START
        for char in value:
            if "a" <= char <= "z":
                char_class = self.LOWER
            elif "0" <= char <= "9":
                char_class = self.DIGIT
            elif char == ".":
                char_class = self.DOT
            else:
                raise SigilIdentityCodecError(
                    f"unsupported grouped set-id character {char!r}"
                )
            self.class_models[context].encode(encoder, char_class)
            if char_class == self.LOWER:
                self.lower_model.encode(encoder, ord(char) - ord("a"))
            elif char_class == self.DIGIT:
                self.digit_model.encode(encoder, ord(char) - ord("0"))
            context = char_class
        self.class_models[context].encode(encoder, self.END)

    def decode(self, decoder: _ArithmeticDecoder) -> str:
        output: list[str] = []
        context = self.START
        while True:
            char_class = self.class_models[context].decode(decoder)
            if char_class == self.END:
                return "".join(output)
            if len(output) >= MAX_STRING_BYTES:
                raise SigilIdentityCodecError("set ID exceeds its bound")
            if char_class == self.LOWER:
                output.append(chr(ord("a") + self.lower_model.decode(decoder)))
            elif char_class == self.DIGIT:
                output.append(chr(ord("0") + self.digit_model.decode(decoder)))
            elif char_class == self.DOT:
                output.append(".")
            else:
                raise SigilIdentityCodecError("invalid set-id character class")
            context = char_class


class _PrefixRemainderCodec:
    UPPER = 0
    LOWER = 1
    END = 2
    START = 3

    def __init__(self) -> None:
        self.class_models = {
            context: _AdaptiveModel(3)
            for context in (self.UPPER, self.LOWER, self.START)
        }
        self.upper_model = _AdaptiveModel(26)
        self.lower_model = _AdaptiveModel(26)

    def encode(self, encoder: _ArithmeticEncoder, value: str) -> None:
        context = self.START
        for char in value:
            if "A" <= char <= "Z":
                char_class = self.UPPER
                symbol = ord(char) - ord("A")
            elif "a" <= char <= "z":
                char_class = self.LOWER
                symbol = ord(char) - ord("a")
            else:
                raise SigilIdentityCodecError(
                    f"unsupported numeric-prefix character {char!r}"
                )
            self.class_models[context].encode(encoder, char_class)
            (
                self.upper_model if char_class == self.UPPER else self.lower_model
            ).encode(encoder, symbol)
            context = char_class
        self.class_models[context].encode(encoder, self.END)

    def decode(self, decoder: _ArithmeticDecoder) -> str:
        output: list[str] = []
        context = self.START
        while True:
            char_class = self.class_models[context].decode(decoder)
            if char_class == self.END:
                return "".join(output)
            if len(output) >= MAX_STRING_BYTES:
                raise SigilIdentityCodecError("numeric prefix exceeds its bound")
            if char_class == self.UPPER:
                output.append(chr(ord("A") + self.upper_model.decode(decoder)))
            elif char_class == self.LOWER:
                output.append(chr(ord("a") + self.lower_model.decode(decoder)))
            else:
                raise SigilIdentityCodecError("invalid numeric-prefix class")
            context = char_class


def _encode_lcp(
    encoder: _ArithmeticEncoder, model: _AdaptiveModel, shared: int
) -> None:
    if shared < 15:
        model.encode(encoder, shared)
    else:
        model.encode(encoder, 15)
        encoder.gamma(shared - 14)


def _decode_lcp(
    decoder: _ArithmeticDecoder, model: _AdaptiveModel, maximum: int
) -> int:
    symbol = model.decode(decoder)
    shared = symbol if symbol < 15 else decoder.gamma(maximum + 1) + 14
    if shared > maximum:
        raise SigilIdentityCodecError("front-coded LCP exceeds the prior string")
    return shared


def _encode_utf8(encoder: _ArithmeticEncoder, value: str) -> None:
    data = value.encode("utf-8")
    if len(data) > MAX_STRING_BYTES:
        raise SigilIdentityCodecError("UTF-8 string exceeds its bound")
    encoder.gamma(len(data) + 1)
    for byte in data:
        encoder.fixed(byte, 8)


def _decode_utf8(decoder: _ArithmeticDecoder) -> str:
    size = decoder.gamma(MAX_STRING_BYTES + 1) - 1
    try:
        return bytes(decoder.fixed(8) for _ in range(size)).decode("utf-8")
    except UnicodeDecodeError as error:
        raise SigilIdentityCodecError("string is not valid UTF-8") from error


def _encode_subset(
    encoder: _ArithmeticEncoder,
    slot_count: int,
    selected_positions: Sequence[int],
) -> None:
    """Uniformly encode a known-size subset without combinadic BigIntegers."""

    selected = tuple(selected_positions)
    if (
        selected != tuple(sorted(selected))
        or len(set(selected)) != len(selected)
        or any(position < 0 or position >= slot_count for position in selected)
    ):
        raise SigilIdentityCodecError("subset positions are invalid")
    selected_set = set(selected)
    remaining_selected = len(selected)
    remaining_slots = slot_count
    for slot in range(slot_count):
        if remaining_selected == 0 or remaining_selected == remaining_slots:
            break
        is_selected = slot in selected_set
        if is_selected:
            encoder.encode(0, remaining_selected, remaining_slots)
            remaining_selected -= 1
        else:
            encoder.encode(remaining_selected, remaining_slots, remaining_slots)
        remaining_slots -= 1


def _decode_subset(
    decoder: _ArithmeticDecoder, slot_count: int, selected_count: int
) -> list[int]:
    if not 0 <= selected_count <= slot_count:
        raise SigilIdentityCodecError("subset shape is invalid")
    output: list[int] = []
    remaining_selected = selected_count
    remaining_slots = slot_count
    for slot in range(slot_count):
        if remaining_selected == 0:
            break
        if remaining_selected == remaining_slots:
            output.extend(range(slot, slot_count))
            break
        target = decoder.scaled_value(remaining_slots)
        if target < remaining_selected:
            decoder.consume(0, remaining_selected, remaining_slots)
            output.append(slot)
            remaining_selected -= 1
        else:
            decoder.consume(remaining_selected, remaining_slots, remaining_slots)
        remaining_slots -= 1
    if len(output) != selected_count:
        raise SigilIdentityCodecError("subset did not decode to the promised size")
    return output


def _encode_positive_composition(
    encoder: _ArithmeticEncoder, counts: Sequence[int]
) -> None:
    if not counts or any(count <= 0 for count in counts):
        raise SigilIdentityCodecError("positive composition has invalid parts")
    if len(counts) == 1:
        return
    positions = []
    cumulative = 0
    for count in counts[:-1]:
        cumulative += count
        positions.append(cumulative - 1)
    _encode_subset(encoder, sum(counts) - 1, positions)


def _decode_positive_composition(
    decoder: _ArithmeticDecoder, total_items: int, part_count: int
) -> list[int]:
    if part_count <= 0 or total_items < part_count:
        raise SigilIdentityCodecError("positive composition shape is invalid")
    if part_count == 1:
        return [total_items]
    positions = _decode_subset(decoder, total_items - 1, part_count - 1)
    boundaries = [position + 1 for position in positions]
    output = []
    previous = 0
    for boundary in boundaries:
        output.append(boundary - previous)
        previous = boundary
    output.append(total_items - previous)
    return output


def _encode_sparse_positions(
    encoder: _ArithmeticEncoder, total_items: int, positions: Sequence[int]
) -> None:
    encoder.gamma(len(positions) + 1)
    _encode_subset(encoder, total_items, positions)


def _decode_sparse_positions(
    decoder: _ArithmeticDecoder, total_items: int
) -> list[int]:
    count = decoder.gamma(total_items + 1) - 1
    return _decode_subset(decoder, total_items, count)


def _split_groupable_card_id(card_id: str) -> tuple[str, str] | None:
    separator = card_id.find("-")
    if separator <= 0:
        return None
    set_id = card_id[:separator]
    if any(char not in SET_CHARACTERS for char in set_id):
        return None
    return set_id, card_id[separator + 1 :]


def _classify_grouped_suffixes(
    card_ids: Sequence[str],
) -> tuple[dict[str, list[tuple[int, str]]], list[str]]:
    parsed: list[tuple[str, int, str, str]] = []
    literals: list[str] = []
    key_counts: collections.Counter[tuple[str, int]] = collections.Counter()
    for card_id in card_ids:
        split = _split_groupable_card_id(card_id)
        if split is None:
            raise SigilIdentityCodecError("generic identity entered grouped profile")
        _set_id, suffix = split
        match = NUMERIC_SUFFIX.fullmatch(suffix)
        if match is None:
            literals.append(suffix)
            continue
        prefix, digits = match.groups()
        if len(digits) > MAX_NUMERIC_DIGITS:
            literals.append(suffix)
            continue
        number = int(digits)
        if number > MAX_CARD_NUMBER:
            literals.append(suffix)
            continue
        parsed.append((prefix, number, digits, suffix))
        key_counts[prefix, number] += 1

    runs: dict[str, list[tuple[int, str]]] = collections.defaultdict(list)
    for prefix, number, digits, suffix in parsed:
        if key_counts[prefix, number] != 1:
            # TG1 and TG01 cannot share one delta address. Keep both exact in the
            # literal lane instead of inventing a disambiguation rule.
            literals.append(suffix)
        else:
            runs[prefix].append((number, digits))
    safe_runs: dict[str, list[tuple[int, str]]] = {}
    for prefix, values in runs.items():
        values.sort(key=lambda value: value[0])
        rice_safe = all(
            (
                number
                if index == 0
                else number - values[index - 1][0] - 1
            )
            >> (6 if index == 0 else 4)
            <= MAX_RICE_QUOTIENT
            for index, (number, _digits) in enumerate(values)
        )
        if rice_safe:
            safe_runs[prefix] = values
        else:
            literals.extend(f"{prefix}{digits}" for _number, digits in values)
    literals.sort(key=_utf8_key)
    return safe_runs, literals


def _encode_front_grouped_strings(
    encoder: _ArithmeticEncoder, values: Sequence[str], *, prefix: bool
) -> None:
    lcp_model = _AdaptiveModel(16)
    remainder_codec = _PrefixRemainderCodec() if prefix else _SetRemainderCodec()
    previous = ""
    for value in values:
        if len(value) > MAX_STRING_BYTES:
            kind = "numeric prefix" if prefix else "grouped set ID"
            raise SigilIdentityCodecError(f"{kind} exceeds its bound")
        shared = 0
        while (
            shared < min(len(previous), len(value))
            and previous[shared] == value[shared]
        ):
            shared += 1
        _encode_lcp(encoder, lcp_model, shared)
        remainder_codec.encode(encoder, value[shared:])
        previous = value


class _DecodeBudget:
    """A single allowance for every identity string a payload may materialize.

    The per-string bounds alone are not enough. Adaptive models saturate near probability
    one, so a repetitive dictionary costs roughly a thousandth of a bit per character;
    measured amplification reaches ~10,000x. Counting characters across every lane bounds
    that directly. The allowance is ~13x the entire 20,523-card catalog, so no plausible
    share is affected. Must stay in step with AdaptiveIdentityCodec.DecodeBudget.
    """

    __slots__ = ("remaining",)

    def __init__(self, remaining: int = MAX_TOTAL_IDENTITY_CHARS) -> None:
        self.remaining = remaining

    def spend(self, amount: int) -> None:
        if amount < 0 or amount > self.remaining:
            raise SigilIdentityCodecError("decoded identity data is too large")
        self.remaining -= amount


def _decode_front_grouped_strings(
    decoder: _ArithmeticDecoder, count: int, *, prefix: bool, budget: _DecodeBudget
) -> list[str]:
    lcp_model = _AdaptiveModel(16)
    remainder_codec = _PrefixRemainderCodec() if prefix else _SetRemainderCodec()
    output: list[str] = []
    previous = ""
    for _ in range(count):
        shared = _decode_lcp(decoder, lcp_model, len(previous))
        value = previous[:shared] + remainder_codec.decode(decoder)
        if not prefix and not value:
            raise SigilIdentityCodecError("grouped set ID must not be empty")
        if output and _utf8_key(value) <= _utf8_key(output[-1]):
            raise SigilIdentityCodecError("front-coded dictionary is not canonical")
        budget.spend(len(value))
        output.append(value)
        previous = value
    return output


def _encode_generic_ids(
    encoder: _ArithmeticEncoder, card_ids: Sequence[str]
) -> None:
    previous = b""
    byte_model = _AdaptiveModel(256)
    for card_id in card_ids:
        encoded = card_id.encode("utf-8")
        if not encoded or len(encoded) > MAX_STRING_BYTES:
            raise SigilIdentityCodecError("generic card ID exceeds its bound")
        shared = 0
        while (
            shared < min(len(previous), len(encoded))
            and previous[shared] == encoded[shared]
        ):
            shared += 1
        remainder = encoded[shared:]
        encoder.gamma(shared + 1)
        encoder.gamma(len(remainder) + 1)
        for byte in remainder:
            byte_model.encode(encoder, byte)
        previous = encoded


def _decode_generic_ids(
    decoder: _ArithmeticDecoder, count: int, budget: _DecodeBudget
) -> list[str]:
    output: list[str] = []
    previous = b""
    byte_model = _AdaptiveModel(256)
    for _ in range(count):
        shared = decoder.gamma(len(previous) + 1) - 1
        remainder_size = decoder.gamma(MAX_STRING_BYTES + 1) - 1
        if shared + remainder_size > MAX_STRING_BYTES:
            raise SigilIdentityCodecError("generic card ID exceeds its bound")
        budget.spend(shared + remainder_size)
        encoded = previous[:shared] + bytes(
            byte_model.decode(decoder) for _ in range(remainder_size)
        )
        if not encoded:
            raise SigilIdentityCodecError("generic card ID must not be empty")
        try:
            card_id = encoded.decode("utf-8")
        except UnicodeDecodeError as error:
            raise SigilIdentityCodecError("generic card ID is not valid UTF-8") from error
        if output and encoded <= previous:
            raise SigilIdentityCodecError("generic card IDs are not canonical")
        output.append(card_id)
        previous = encoded
    return output


def _encode_identity_section(
    encoder: _ArithmeticEncoder,
    rows_by_id: Mapping[str, Sequence[PhysicalEntry]],
) -> tuple[list[str], int]:
    grouped_ids: list[str] = []
    generic_ids: list[str] = []
    for card_id in rows_by_id:
        (
            grouped_ids
            if _split_groupable_card_id(card_id) is not None
            else generic_ids
        ).append(card_id)
    grouped_ids.sort(key=_utf8_key)
    generic_ids.sort(key=_utf8_key)

    has_generic_lane = bool(generic_ids)
    encoder.uniform_bit(1 if has_generic_lane else 0)
    total_identity_count = len(grouped_ids) + len(generic_ids)
    if total_identity_count > MAX_IDENTITY_COUNT:
        raise SigilIdentityCodecError("identity count exceeds its bound")
    encoder.gamma(total_identity_count + 1)
    if has_generic_lane:
        encoder.gamma(len(generic_ids))

    by_set: dict[str, list[str]] = collections.defaultdict(list)
    for card_id in grouped_ids:
        split = _split_groupable_card_id(card_id)
        assert split is not None
        by_set[split[0]].append(card_id)
    set_ids = sorted(by_set, key=_utf8_key)
    for card_ids in by_set.values():
        card_ids.sort(key=_utf8_key)

    if len(set_ids) > MAX_SET_COUNT:
        raise SigilIdentityCodecError("set count exceeds its bound")
    encoder.gamma(len(set_ids) + 1)
    _encode_front_grouped_strings(encoder, set_ids, prefix=False)
    if grouped_ids:
        _encode_positive_composition(
            encoder, [len(by_set[set_id]) for set_id in set_ids]
        )

    classified = {
        set_id: _classify_grouped_suffixes(by_set[set_id]) for set_id in set_ids
    }
    prefixes = sorted(
        {
            run_prefix
            for runs, _literals in classified.values()
            for run_prefix in runs
        },
        key=_utf8_key,
    )
    if len(prefixes) > MAX_PREFIX_COUNT:
        raise SigilIdentityCodecError("prefix count exceeds its bound")
    prefix_index = {value: index for index, value in enumerate(prefixes)}
    encoder.gamma(len(prefixes) + 1)
    _encode_front_grouped_strings(encoder, prefixes, prefix=True)

    literal_presence_model = _AdaptiveModel(2)
    run_count_model = _AdaptiveModel(8)
    run_prefix_model = _AdaptiveModel(max(1, len(prefixes)))
    shapes: list[tuple[str, list[tuple[str, list[tuple[int, str]]]], list[str]]] = []
    for set_id in set_ids:
        runs, literals = classified[set_id]
        ordered_runs = sorted(runs.items(), key=lambda item: _utf8_key(item[0]))
        shapes.append((set_id, ordered_runs, literals))
        literal_presence_model.encode(encoder, 1 if literals else 0)
        if literals:
            encoder.gamma(len(literals))
        run_count = len(ordered_runs)
        if run_count > MAX_RUN_COUNT:
            raise SigilIdentityCodecError("run count exceeds its bound")
        if run_count < 7:
            run_count_model.encode(encoder, run_count)
        else:
            run_count_model.encode(encoder, 7)
            encoder.gamma(run_count - 6)
        for run_prefix, _values in ordered_runs:
            run_prefix_model.encode(encoder, prefix_index[run_prefix])
        if run_count > 1:
            _encode_positive_composition(
                encoder, [len(values) for _run_prefix, values in ordered_runs]
            )

    padding_model = _AdaptiveModel(2)
    ordered_grouped_ids: list[str] = []
    for set_id, runs, literals in shapes:
        for run_prefix, values in runs:
            previous_number = 0
            for index, (number, digits) in enumerate(values):
                if index == 0:
                    encoder.rice(number + 1, 6)
                else:
                    encoder.rice(number - previous_number, 4)
                previous_number = number
                canonical_width = len(str(number))
                padded = len(digits) != canonical_width
                padding_model.encode(encoder, 1 if padded else 0)
                if padded:
                    encoder.gamma(len(digits) - canonical_width)
                ordered_grouped_ids.append(f"{set_id}-{run_prefix}{digits}")
        for suffix in literals:
            _encode_utf8(encoder, suffix)
            ordered_grouped_ids.append(f"{set_id}-{suffix}")

    if set(ordered_grouped_ids) != set(grouped_ids):
        raise SigilIdentityCodecError("grouped identity profile lost an ID")
    if has_generic_lane:
        _encode_generic_ids(encoder, generic_ids)
    return ordered_grouped_ids + generic_ids, (
        PROFILE_GROUPED_WITH_GENERIC if has_generic_lane else PROFILE_GROUPED
    )


def _decode_identity_section(
    decoder: _ArithmeticDecoder,
) -> tuple[list[str], int]:
    has_generic_lane = decoder.uniform_bit() == 1
    total_identity_count = (
        decoder.gamma(MAX_IDENTITY_COUNT + 1) - 1
    )
    generic_count = (
        decoder.gamma(total_identity_count)
        if has_generic_lane
        else 0
    )
    if has_generic_lane and generic_count < 1:
        raise SigilIdentityCodecError("generic lane must contain an identity")
    grouped_count = total_identity_count - generic_count

    set_count = decoder.gamma(MAX_SET_COUNT + 1) - 1
    if set_count > grouped_count:
        raise SigilIdentityCodecError("set count exceeds grouped identity count")
    if bool(grouped_count) != bool(set_count):
        raise SigilIdentityCodecError("grouped identities and set dictionary disagree")
    budget = _DecodeBudget()
    set_ids = _decode_front_grouped_strings(
        decoder, set_count, prefix=False, budget=budget
    )
    set_counts = (
        _decode_positive_composition(decoder, grouped_count, set_count)
        if set_count
        else []
    )

    prefix_count = decoder.gamma(MAX_PREFIX_COUNT + 1) - 1
    prefixes = _decode_front_grouped_strings(
        decoder, prefix_count, prefix=True, budget=budget
    )
    literal_presence_model = _AdaptiveModel(2)
    run_count_model = _AdaptiveModel(8)
    run_prefix_model = _AdaptiveModel(max(1, prefix_count))
    shapes: list[tuple[str, int, list[tuple[str, int]]]] = []
    for set_id, set_identity_count in zip(set_ids, set_counts):
        has_literals = literal_presence_model.decode(decoder) == 1
        literal_count = (
            decoder.gamma(set_identity_count) if has_literals else 0
        )
        if literal_count > set_identity_count:
            raise SigilIdentityCodecError("literal count exceeds its set")
        run_count_symbol = run_count_model.decode(decoder)
        run_count = (
            run_count_symbol
            if run_count_symbol < 7
            else decoder.gamma(MAX_RUN_COUNT - 6) + 6
        )
        if run_count > MAX_RUN_COUNT:
            raise SigilIdentityCodecError("run count exceeds its bound")
        if run_count and not prefixes:
            raise SigilIdentityCodecError("numeric run has no prefix dictionary")
        run_prefixes = [
            prefixes[run_prefix_model.decode(decoder)] for _ in range(run_count)
        ]
        numeric_count = set_identity_count - literal_count
        if bool(numeric_count) != bool(run_count):
            raise SigilIdentityCodecError("numeric count and run count disagree")
        run_counts = (
            _decode_positive_composition(decoder, numeric_count, run_count)
            if run_count
            else []
        )
        shapes.append(
            (set_id, literal_count, list(zip(run_prefixes, run_counts)))
        )

    padding_model = _AdaptiveModel(2)
    grouped_ids: list[str] = []
    for set_id, literal_count, runs in shapes:
        for run_prefix, run_size in runs:
            previous_number = 0
            for index in range(run_size):
                if index == 0:
                    number = decoder.rice(6, MAX_CARD_NUMBER + 1) - 1
                else:
                    maximum_delta = MAX_CARD_NUMBER - previous_number
                    number = previous_number + decoder.rice(4, maximum_delta)
                previous_number = number
                width = len(str(number))
                if padding_model.decode(decoder) == 1:
                    width += decoder.gamma(MAX_NUMERIC_DIGITS - width)
                if width > MAX_NUMERIC_DIGITS:
                    raise SigilIdentityCodecError("numeric suffix width exceeds its bound")
                grouped_id = f"{set_id}-{run_prefix}{str(number).zfill(width)}"
                budget.spend(len(grouped_id))
                grouped_ids.append(grouped_id)
        for _ in range(literal_count):
            grouped_id = f"{set_id}-{_decode_utf8(decoder)}"
            budget.spend(len(grouped_id))
            grouped_ids.append(grouped_id)

    if len(grouped_ids) != grouped_count or len(set(grouped_ids)) != len(grouped_ids):
        raise SigilIdentityCodecError("grouped identities are not unique")
    generic_ids = (
        _decode_generic_ids(decoder, generic_count, budget)
        if has_generic_lane
        else []
    )
    ordered_ids = grouped_ids + generic_ids
    if len(set(ordered_ids)) != total_identity_count:
        raise SigilIdentityCodecError("identity lanes overlap")
    return ordered_ids, (
        PROFILE_GROUPED_WITH_GENERIC if has_generic_lane else PROFILE_GROUPED
    )


def _encode_physical_section(
    encoder: _ArithmeticEncoder,
    ordered_ids: Sequence[str],
    rows_by_id: Mapping[str, Sequence[PhysicalEntry]],
) -> None:
    ordered_rows: list[PhysicalEntry] = []
    row_counts: list[int] = []
    for card_id in ordered_ids:
        variants = sorted(rows_by_id[card_id], key=_entry_key)
        row_counts.append(len(variants))
        ordered_rows.extend(variants)

    if len(ordered_rows) > MAX_ROW_COUNT:
        raise SigilIdentityCodecError("row count exceeds its bound")
    multiple_rows = any(count != 1 for count in row_counts)
    encoder.uniform_bit(1 if multiple_rows else 0)
    if multiple_rows:
        additional_rows = len(ordered_rows) - len(ordered_ids)
        encoder.gamma(additional_rows + 1)
        _encode_positive_composition(encoder, row_counts)

    printing_model = _AdaptiveModel(len(PRINTING_VALUES) + 1)
    for entry in ordered_rows:
        try:
            symbol = PRINTING_VALUES.index(entry.printing_type)
        except ValueError:
            symbol = len(PRINTING_VALUES)
        printing_model.encode(encoder, symbol)
        if symbol == len(PRINTING_VALUES):
            _encode_utf8(encoder, entry.printing_type)

    condition_model = _AdaptiveModel(len(CONDITION_VALUES) + 1)
    for entry in ordered_rows:
        try:
            symbol = CONDITION_VALUES.index(entry.raw_condition)
        except ValueError:
            symbol = len(CONDITION_VALUES)
        condition_model.encode(encoder, symbol)
        if symbol == len(CONDITION_VALUES):
            if entry.raw_condition is None:
                raise SigilIdentityCodecError("condition escape cannot carry null")
            _encode_utf8(encoder, entry.raw_condition)

    _encode_sparse_positions(
        encoder,
        len(ordered_rows),
        [
            index
            for index, entry in enumerate(ordered_rows)
            if entry.is_first_edition
        ],
    )

    graded_positions = [
        index for index, entry in enumerate(ordered_rows) if entry.is_graded
    ]
    _encode_sparse_positions(encoder, len(ordered_rows), graded_positions)
    grade_presence_model = _AdaptiveModel(2)
    for index in graded_positions:
        score = ordered_rows[index].grade_score_tenths
        grade_presence_model.encode(encoder, 1 if score is not None else 0)
        if score is not None:
            encoder.gamma(score + 1)

    quantity_positions = [
        index for index, entry in enumerate(ordered_rows) if entry.quantity != 1
    ]
    _encode_sparse_positions(encoder, len(ordered_rows), quantity_positions)
    for index in quantity_positions:
        encoder.gamma(ordered_rows[index].quantity - 1)

    tag_positions = [
        index for index, entry in enumerate(ordered_rows) if entry.variant_tags
    ]
    _encode_sparse_positions(encoder, len(ordered_rows), tag_positions)
    for index in tag_positions:
        tags = ordered_rows[index].variant_tags
        if len(tags) > MAX_TAGS_PER_ENTRY:
            raise SigilIdentityCodecError("tag count exceeds its bound")
        encoder.gamma(len(tags))
        for tag in tags:
            _encode_utf8(encoder, tag)


def _decode_physical_section(
    decoder: _ArithmeticDecoder, ordered_ids: Sequence[str]
) -> list[PhysicalEntry]:
    identity_count = len(ordered_ids)
    if identity_count > MAX_ROW_COUNT:
        raise SigilIdentityCodecError("row count exceeds its bound")
    multiple_rows = decoder.uniform_bit() == 1
    if multiple_rows:
        additional_rows = decoder.gamma(MAX_ROW_COUNT - identity_count + 1) - 1
        if additional_rows < 1:
            raise SigilIdentityCodecError("multiple-row flag has no additional rows")
        row_count = identity_count + additional_rows
        if row_count > MAX_ROW_COUNT:
            raise SigilIdentityCodecError("row count exceeds its bound")
        row_counts = _decode_positive_composition(
            decoder, row_count, identity_count
        )
    else:
        row_count = identity_count
        row_counts = [1] * identity_count
    row_card_ids = [
        card_id
        for card_id, count in zip(ordered_ids, row_counts)
        for _ in range(count)
    ]

    printing_model = _AdaptiveModel(len(PRINTING_VALUES) + 1)
    printing_types: list[str] = []
    for _ in range(row_count):
        symbol = printing_model.decode(decoder)
        printing_types.append(
            PRINTING_VALUES[symbol]
            if symbol < len(PRINTING_VALUES)
            else _decode_utf8(decoder)
        )

    condition_model = _AdaptiveModel(len(CONDITION_VALUES) + 1)
    raw_conditions: list[str | None] = []
    for _ in range(row_count):
        symbol = condition_model.decode(decoder)
        raw_conditions.append(
            CONDITION_VALUES[symbol]
            if symbol < len(CONDITION_VALUES)
            else _decode_utf8(decoder)
        )

    first_positions = set(_decode_sparse_positions(decoder, row_count))
    graded_positions = _decode_sparse_positions(decoder, row_count)
    graded_set = set(graded_positions)
    grade_scores: dict[int, int | None] = {}
    grade_presence_model = _AdaptiveModel(2)
    for index in graded_positions:
        has_score = grade_presence_model.decode(decoder) == 1
        grade_scores[index] = (
            decoder.gamma(MAX_GRADE_TENTHS + 1) - 1 if has_score else None
        )

    quantity_positions = _decode_sparse_positions(decoder, row_count)
    quantities = {
        index: decoder.gamma(MAX_QUANTITY - 1) + 1
        for index in quantity_positions
    }

    tag_positions = _decode_sparse_positions(decoder, row_count)
    tags: dict[int, tuple[str, ...]] = {}
    total_tag_count = 0
    for index in tag_positions:
        tag_count = decoder.gamma(MAX_TAGS_PER_ENTRY)
        total_tag_count += tag_count
        if total_tag_count > MAX_TOTAL_TAGS:
            raise SigilIdentityCodecError("total variant tag count exceeds its bound")
        decoded_tags = tuple(_decode_utf8(decoder) for _ in range(tag_count))
        if tuple(sorted(set(decoded_tags), key=_utf8_key)) != decoded_tags:
            raise SigilIdentityCodecError("variant tags are not canonical")
        tags[index] = decoded_tags

    return [
        PhysicalEntry(
            card_id=row_card_ids[index],
            quantity=quantities.get(index, 1),
            printing_type=printing_types[index],
            is_first_edition=index in first_positions,
            is_graded=index in graded_set,
            grade_score_tenths=grade_scores.get(index),
            raw_condition=raw_conditions[index],
            variant_tags=tags.get(index, ()),
        )
        for index in range(row_count)
    ]


def _encode_core(
    entries: Sequence[PhysicalEntry],
) -> tuple[bytes, int]:
    rows_by_id: dict[str, list[PhysicalEntry]] = collections.defaultdict(list)
    for entry in entries:
        rows_by_id[entry.card_id].append(entry)
    encoder = _ArithmeticEncoder()
    ordered_ids, profile = _encode_identity_section(encoder, rows_by_id)
    _encode_physical_section(encoder, ordered_ids, rows_by_id)
    core = encoder.finish()
    if len(core) > MAX_CORE_BYTES:
        raise SigilIdentityCodecError("arithmetic core exceeds its bound")
    return core, profile


def _decode_core(core: bytes) -> tuple[tuple[PhysicalEntry, ...], int]:
    decoder = _ArithmeticDecoder(core)
    ordered_ids, profile = _decode_identity_section(decoder)
    entries = _decode_physical_section(decoder, ordered_ids)
    normalized = normalize_entries(entries)
    if len(normalized) != len(entries):
        raise SigilIdentityCodecError("physical entries are not canonical")
    return normalized, profile


def _normalize_extensions(
    extensions: Mapping[int, bytes] | Iterable[tuple[int, bytes]],
) -> tuple[tuple[int, bytes], ...]:
    items = (
        list(extensions.items())
        if isinstance(extensions, Mapping)
        else list(extensions)
    )
    if len(items) > MAX_EXTENSION_COUNT:
        raise SigilIdentityCodecError("extension count exceeds its bound")
    normalized: list[tuple[int, bytes]] = []
    seen: set[int] = set()
    for extension_id, value in items:
        if (
            not isinstance(extension_id, int)
            or extension_id <= 0
            or extension_id > 0x7FFFFFFF
        ):
            raise SigilIdentityCodecError(
                "extension IDs must be positive 31-bit integers"
            )
        if extension_id in seen:
            raise SigilIdentityCodecError("extension IDs must be unique")
        seen.add(extension_id)
        data = bytes(value)
        if len(data) > MAX_EXTENSION_BYTES:
            raise SigilIdentityCodecError("extension exceeds its size bound")
        normalized.append((extension_id, data))
    return tuple(sorted(normalized))


def encode_manifest(
    entries: Iterable[PhysicalEntry],
    *,
    schema_version: int = 6,
    catalog_asset_version: int = 0,
    extensions: Mapping[int, bytes] | Iterable[tuple[int, bytes]] = (),
) -> bytes:
    """Encode a checksum-free MS manifest for ``SigilCodeCodec`` to wrap."""

    metadata = ShareMetadata(schema_version, catalog_asset_version)
    normalized_entries = normalize_entries(entries)
    if len(normalized_entries) > MAX_ROW_COUNT:
        raise SigilIdentityCodecError("entry count exceeds its bound")
    unique_identity_count = len({entry.card_id for entry in normalized_entries})
    if unique_identity_count > MAX_IDENTITY_COUNT:
        raise SigilIdentityCodecError("identity count exceeds its bound")
    core, _profile = _encode_core(normalized_entries)
    normalized_extensions = _normalize_extensions(extensions)

    output = bytearray(MAGIC)
    output.append(ENVELOPE_VERSION)
    output.append(SHARE_TYPE_COLLECTION)
    output += _encode_uleb128(metadata.schema_version)
    output += _encode_uleb128(metadata.catalog_asset_version)
    output += _encode_uleb128(len(core))
    output += core
    output += _encode_uleb128(len(normalized_extensions))
    for extension_id, value in normalized_extensions:
        output += _encode_uleb128(extension_id)
        output += _encode_uleb128(len(value))
        output += value
    if len(output) > MAX_ENVELOPE_BYTES:
        raise SigilIdentityCodecError("MS envelope exceeds its bound")
    return bytes(output)


def decode_manifest(data: bytes) -> DecodedShare:
    """Decode an MS manifest after the outer Sigil checksum has been verified."""

    if len(data) > MAX_ENVELOPE_BYTES:
        raise SigilIdentityCodecError("MS envelope exceeds its bound")
    cursor = _ByteCursor(bytes(data))
    if cursor.read(2) != MAGIC:
        raise SigilIdentityCodecError("unknown share magic")
    if cursor.read_byte() != ENVELOPE_VERSION:
        raise SigilIdentityCodecError("unsupported envelope version")
    if cursor.read_byte() != SHARE_TYPE_COLLECTION:
        raise SigilIdentityCodecError("unsupported share type")
    metadata = ShareMetadata(
        schema_version=cursor.read_uleb128(MAX_SCHEMA_VERSION),
        catalog_asset_version=cursor.read_uleb128(MAX_CATALOG_ASSET_VERSION),
    )
    core_size = cursor.read_uleb128(MAX_CORE_BYTES)
    core = cursor.read(core_size)
    entries, profile = _decode_core(core)

    extension_count = cursor.read_uleb128(MAX_EXTENSION_COUNT)
    extensions: list[tuple[int, bytes]] = []
    previous_extension_id = 0
    for _ in range(extension_count):
        extension_id = cursor.read_uleb128(0x7FFFFFFF)
        if extension_id <= previous_extension_id:
            raise SigilIdentityCodecError(
                "extension IDs must be ascending, unique, and non-zero"
            )
        extension_size = cursor.read_uleb128(MAX_EXTENSION_BYTES)
        extensions.append((extension_id, cursor.read(extension_size)))
        previous_extension_id = extension_id
    if cursor.remaining:
        raise SigilIdentityCodecError("trailing bytes follow the MS envelope")
    return DecodedShare(
        metadata=metadata,
        entries=entries,
        extensions=tuple(extensions),
        profile=profile,
    )


__all__ = [
    "DecodedShare",
    "ENVELOPE_VERSION",
    "MAGIC",
    "PROFILE_GROUPED",
    "PROFILE_GROUPED_WITH_GENERIC",
    "PhysicalEntry",
    "SHARE_TYPE_COLLECTION",
    "ShareMetadata",
    "SigilIdentityCodecError",
    "decode_manifest",
    "encode_manifest",
    "normalize_entries",
]
