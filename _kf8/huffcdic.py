"""Lossless HUFF/CDIC compression for native Kindle AZW3 text records."""

from array import array
from collections import Counter, defaultdict
import heapq
import itertools
import struct


def train_phrases(sample, merges=4096, max_length=64):
    phrases = [bytes([value]) for value in range(256)]
    if not sample:
        return phrases
    values = array("i", iter(sample))
    previous = array("i", range(-1, len(sample) - 1))
    following = array("i", range(1, len(sample) + 1))
    following[-1] = -1
    positions = defaultdict(set)
    for index in range(len(sample) - 1):
        positions[(values[index], values[index + 1])].add(index)
    heap = [(-len(indices), pair) for pair, indices in positions.items()]
    heapq.heapify(heap)
    blocked = set()
    for _ in range(merges):
        while heap:
            negative, pair = heapq.heappop(heap)
            if pair not in blocked and -negative == len(positions[pair]):
                break
        else:
            break
        if -negative < 8:
            break
        phrase = phrases[pair[0]] + phrases[pair[1]]
        if len(phrase) > max_length:
            blocked.add(pair)
            continue
        token = len(phrases)
        phrases.append(phrase)
        touched = set()
        for index in list(positions[pair]):
            right = following[index]
            if right < 0 or values[index] != pair[0] or values[right] != pair[1]:
                continue
            left, next_index = previous[index], following[right]
            old_pairs = [(index, pair)]
            if left >= 0:
                old_pairs.append((left, (values[left], values[index])))
            if next_index >= 0:
                old_pairs.append((right, (values[right], values[next_index])))
            for location, old_pair in old_pairs:
                positions[old_pair].discard(location)
                touched.add(old_pair)
            values[index] = token
            values[right] = -1
            following[index] = next_index
            if next_index >= 0:
                previous[next_index] = index
            new_pairs = []
            if left >= 0:
                new_pairs.append((left, (values[left], token)))
            if next_index >= 0:
                new_pairs.append((index, (token, values[next_index])))
            for location, new_pair in new_pairs:
                positions[new_pair].add(location)
                touched.add(new_pair)
        for changed in touched:
            if positions[changed] and changed not in blocked:
                heapq.heappush(heap, (-len(positions[changed]), changed))
    return list(dict.fromkeys(phrases))


def make_trie(phrases):
    nodes = [{}]
    for token, phrase in enumerate(phrases):
        node = 0
        for byte in phrase:
            child = nodes[node].get(byte)
            if child is None:
                child = len(nodes)
                nodes[node][byte] = child
                nodes.append({})
            node = child
        nodes[node][-1] = token
    return nodes


def token_ids(data, nodes):
    position = 0
    while position < len(data):
        node = nodes[0][data[position]]
        token = nodes[node][-1]
        end = position + 1
        cursor = end
        while cursor < len(data):
            child = nodes[node].get(data[cursor])
            if child is None:
                break
            node = child
            cursor += 1
            if -1 in nodes[node]:
                token, end = nodes[node][-1], cursor
        yield token
        position = end


def _code_lengths(frequencies):
    sequence = itertools.count()
    heap = [(count, next(sequence), phrase) for phrase, count in frequencies.items()]
    heapq.heapify(heap)
    while len(heap) > 1:
        left_count, _, left = heapq.heappop(heap)
        right_count, _, right = heapq.heappop(heap)
        heapq.heappush(heap, (left_count + right_count, next(sequence), (left, right)))
    lengths = {}
    pending = [(heap[0][2], 0)]
    while pending:
        node, depth = pending.pop()
        if isinstance(node, bytes):
            lengths[node] = depth
        else:
            pending.extend((child, depth + 1) for child in node)
    return lengths


def _dictionary(frequencies):
    lengths = _code_lengths(frequencies)
    if max(lengths.values()) > 31:
        return None
    ordered = sorted(lengths, key=lambda phrase: (lengths[phrase], phrase))
    codes = {}
    bounds = {}
    code = 0
    previous_length = 0
    for index, phrase in enumerate(ordered):
        length = lengths[phrase]
        code <<= length - previous_length
        inverted = (1 << length) - 1 - code
        codes[phrase] = (inverted, length)
        if length not in bounds:
            bounds[length] = [inverted, inverted + index]
        bounds[length][0] = inverted
        code += 1
        previous_length = length

    # Short codes use a prefix lookup. Longer codes use length-specific
    # bounds and reverse-code dictionary indexes.
    prefixes = [9] * 256
    for phrase, (value, length) in codes.items():
        if length <= 8:
            first = value << (8 - length)
            entry = (bounds[length][1] << 8) | 0x80 | length
            prefixes[first:first + (1 << (8 - length))] = [entry] * (1 << (8 - length))
    limits = []
    for length in range(1, 33):
        minimum, maximum = bounds.get(length, ((1 << length) - 1, 0))
        limits.extend((minimum, maximum))
    huff = (
        b"HUFF" + struct.pack(">III", 24, 24, 1048) + bytes(8)
        + struct.pack(">256I", *prefixes) + struct.pack(">64I", *limits)
    )
    dictionaries = [huff]
    for start in range(0, len(ordered), 256):
        group = ordered[start:start + 256]
        offsets, entries = [], bytearray()
        for phrase in group:
            offsets.append(len(group) * 2 + len(entries))
            entries.extend(struct.pack(">H", 0x8000 | len(phrase)))
            entries.extend(phrase)
        dictionaries.append(
            b"CDIC" + struct.pack(">III", 16, len(ordered), 8)
            + struct.pack(f">{len(offsets)}H", *offsets) + entries
        )
    return codes, dictionaries


def _pack_codes(codes):
    output = bytearray()
    accumulator = 0
    bits = 0
    for value, length in codes:
        accumulator = (accumulator << length) | value
        bits += length
        while bits >= 8:
            bits -= 8
            output.append((accumulator >> bits) & 255)
        accumulator &= (1 << bits) - 1
    if bits:
        output.append(accumulator << (8 - bits))
    return bytes(output)


class HuffmanCodec:
    """Read a native dictionary and reuse its codes for image-compatibility edits."""

    def __init__(self, dictionaries):
        huff = dictionaries[0]
        if huff[:8] != b"HUFF\0\0\0\x18":
            raise ValueError("Invalid Kindle Huffman header.")
        first, second = struct.unpack_from(">II", huff, 8)
        self.prefixes = struct.unpack_from(">256I", huff, first)
        self.bounds = struct.unpack_from(">64I", huff, second)
        self.entries = []
        for record in dictionaries[1:]:
            if record[:8] != b"CDIC\0\0\0\x10":
                raise ValueError("Invalid Kindle phrase dictionary.")
            total, width = struct.unpack_from(">II", record, 8)
            if not 0 <= width <= 16 or total < len(self.entries):
                raise ValueError("Invalid Kindle phrase count.")
            count = min(1 << width, total - len(self.entries))
            for index in range(count):
                offset = 16 + struct.unpack_from(">H", record, 16 + 2 * index)[0]
                length = struct.unpack_from(">H", record, offset)[0]
                end = offset + 2 + (length & 0x7fff)
                if end > len(record):
                    raise ValueError("Truncated Kindle phrase dictionary.")
                self.entries.append((record[offset + 2:end], bool(length & 0x8000)))
        if not self.entries or len(self.entries) != total:
            raise ValueError("Incomplete Kindle phrase dictionary.")
        self.expanded = {}
        self.active = set()
        self.encoding = None

    def _lookup(self, word):
        prefix = self.prefixes[word >> 24]
        length = prefix & 31
        if not length:
            raise ValueError("Invalid Kindle Huffman code length.")
        maximum = prefix >> 8
        if not prefix & 128:
            while length <= 31 and word >> (32 - length) < self.bounds[(length - 1) * 2]:
                length += 1
            if length > 31:
                raise ValueError("Invalid Kindle Huffman code.")
            maximum = self.bounds[(length - 1) * 2 + 1]
        return length, maximum - (word >> (32 - length))

    def _phrase(self, index):
        if not 0 <= index < len(self.entries) or index in self.active:
            raise ValueError("Invalid or cyclic Kindle phrase reference.")
        if index not in self.expanded:
            data, literal = self.entries[index]
            self.active.add(index)
            try:
                self.expanded[index] = data if literal else self.decompress(data)
            finally:
                self.active.remove(index)
        return self.expanded[index]

    def decompress(self, data):
        output = bytearray()
        bit = 0
        while bit < len(data) * 8:
            start = bit // 8
            word = int.from_bytes(data[start:start + 5].ljust(5, b"\0"), "big")
            word = (word >> (8 - bit % 8)) & 0xffffffff
            length, index = self._lookup(word)
            bit += length
            if bit > len(data) * 8:
                break
            output.extend(self._phrase(index))
        return bytes(output)

    def compress(self, data):
        if self.encoding is None:
            phrases, codes = [], []
            for index in range(len(self.entries)):
                for length in range(1, 32):
                    maximum = self.bounds[(length - 1) * 2 + 1]
                    value = maximum - index
                    if 0 <= value < 1 << length:
                        if self._lookup(value << (32 - length)) == (length, index):
                            phrases.append(self._phrase(index))
                            codes.append((value, length))
                            break
                else:
                    raise ValueError("The Kindle phrase has no encoding.")
            self.encoding = (make_trie(phrases), codes)
        nodes, codes = self.encoding
        try:
            return _pack_codes(codes[token] for token in token_ids(data, nodes))
        except KeyError as error:
            raise ValueError("The Kindle dictionary cannot encode the image compatibility edit.") from error


def compress_records(records):
    """Return a native Huffman candidate and its literal phrase dictionaries."""
    if not any(records):
        return [], []
    if len(records) <= 256:
        sample = b"".join(records)
    else:
        sample = b"".join(records[index * (len(records) - 1) // 255] for index in range(256))
    phrases = train_phrases(sample)
    nodes = make_trie(phrases)
    counts = [1 if len(phrase) == 1 else 0 for phrase in phrases]
    for record in records:
        for token in token_ids(record, nodes):
            counts[token] += 1
    dictionary = _dictionary({
        phrase: count for phrase, count in zip(phrases, counts) if count
    })
    if dictionary is None:
        return [], []
    codes, dictionaries = dictionary
    code_table = [codes.get(phrase) for phrase in phrases]
    compressed = [
        _pack_codes(code_table[token] for token in token_ids(record, nodes))
        for record in records
    ]
    return compressed, dictionaries
