// Tiny Protocol Buffers wire-format codec: just what the Tylö protocol needs.
// See proto/tylo.proto. Mirrors python/tylo/pb.py.
#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace tylo::pb {

enum WireType : uint8_t { kVarint = 0, kFixed64 = 1, kLen = 2, kFixed32 = 5 };

// Appends to a growable byte vector.
class Writer {
 public:
  Writer& Uint(uint32_t field, uint64_t value);
  Writer& Bool(uint32_t field, bool value) { return Uint(field, value ? 1 : 0); }
  Writer& Bytes(uint32_t field, const uint8_t* data, size_t len);
  Writer& String(uint32_t field, const std::string& s) {
    return Bytes(field, reinterpret_cast<const uint8_t*>(s.data()), s.size());
  }
  Writer& Message(uint32_t field, const Writer& inner) { return Bytes(field, inner.data(), inner.size()); }
  // Text as unpacked repeated uint32 UTF-16 code units, like the panel.
  Writer& Utf16(uint32_t field, const std::string& utf8);

  const uint8_t* data() const { return buf_.data(); }
  size_t size() const { return buf_.size(); }
  const std::vector<uint8_t>& bytes() const { return buf_; }

 private:
  void Varint(uint64_t v);
  std::vector<uint8_t> buf_;
};

// One decoded field. For kLen fields `data`/`len` point into the source buffer.
struct Field {
  uint32_t number = 0;
  WireType type = kVarint;
  uint64_t value = 0;
  const uint8_t* data = nullptr;
  size_t len = 0;
};

// Iterates the fields of a message without copying.
class Reader {
 public:
  Reader(const uint8_t* data, size_t len) : data_(data), len_(len) {}
  // Returns false at the end of the message or on malformed input (check ok()).
  bool Next(Field* f);
  bool ok() const { return ok_; }

 private:
  bool Varint(uint64_t* out);
  const uint8_t* data_;
  size_t len_;
  size_t pos_ = 0;
  bool ok_ = true;
};

// Decodes a packed run of varints and appends them to `out`. Returns false if malformed.
bool AppendPackedVarints(const uint8_t* data, size_t len, std::vector<uint32_t>* out);

std::vector<uint16_t> Utf8ToUtf16(const std::string& utf8);
std::string Utf16ToUtf8(const std::vector<uint32_t>& units);

}  // namespace tylo::pb
