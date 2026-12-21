#include "pb.h"

namespace tylo::pb {

void Writer::Varint(uint64_t v) {
  while (v >= 0x80) {
    buf_.push_back(static_cast<uint8_t>(v) | 0x80);
    v >>= 7;
  }
  buf_.push_back(static_cast<uint8_t>(v));
}

Writer& Writer::Uint(uint32_t field, uint64_t value) {
  Varint((static_cast<uint64_t>(field) << 3) | kVarint);
  Varint(value);
  return *this;
}

Writer& Writer::Bytes(uint32_t field, const uint8_t* data, size_t len) {
  Varint((static_cast<uint64_t>(field) << 3) | kLen);
  Varint(len);
  buf_.insert(buf_.end(), data, data + len);
  return *this;
}

Writer& Writer::Utf16(uint32_t field, const std::string& utf8) {
  for (uint16_t unit : Utf8ToUtf16(utf8)) { Uint(field, unit); }
  return *this;
}

bool Reader::Varint(uint64_t* out) {
  uint64_t result = 0;
  for (int shift = 0; shift < 64; shift += 7) {
    if (pos_ >= len_) { return false; }
    uint8_t b = data_[pos_++];
    result |= static_cast<uint64_t>(b & 0x7F) << shift;
    if (!(b & 0x80)) {
      *out = result;
      return true;
    }
  }
  return false;
}

bool Reader::Next(Field* f) {
  if (!ok_ || pos_ >= len_) { return false; }
  uint64_t key;
  if (!Varint(&key) || (key >> 3) == 0) {
    ok_ = false;
    return false;
  }
  f->number = static_cast<uint32_t>(key >> 3);
  f->type = static_cast<WireType>(key & 7);
  f->data = nullptr;
  f->len = 0;
  f->value = 0;
  switch (f->type) {
    case kVarint:
      if (!Varint(&f->value)) { ok_ = false; }
      break;
    case kLen: {
      uint64_t len;
      if (!Varint(&len) || len > len_ - pos_) {
        ok_ = false;
        break;
      }
      f->data = data_ + pos_;
      f->len = static_cast<size_t>(len);
      pos_ += f->len;
      break;
    }
    case kFixed64:
    case kFixed32: {
      size_t n = f->type == kFixed64 ? 8 : 4;
      if (len_ - pos_ < n) {
        ok_ = false;
        break;
      }
      for (size_t i = 0; i < n; i++) { f->value |= static_cast<uint64_t>(data_[pos_ + i]) << (8 * i); }
      pos_ += n;
      break;
    }
    default: ok_ = false;
  }
  return ok_;
}

bool AppendPackedVarints(const uint8_t* data, size_t len, std::vector<uint32_t>* out) {
  size_t pos = 0;
  while (pos < len) {
    uint64_t result = 0;
    int shift = 0;
    bool done = false;
    while (pos < len && shift < 64) {
      uint8_t b = data[pos++];
      result |= static_cast<uint64_t>(b & 0x7F) << shift;
      if (!(b & 0x80)) {
        done = true;
        break;
      }
      shift += 7;
    }
    if (!done) { return false; }
    out->push_back(static_cast<uint32_t>(result));
  }
  return true;
}

std::vector<uint16_t> Utf8ToUtf16(const std::string& s) {
  std::vector<uint16_t> out;
  size_t i = 0;
  while (i < s.size()) {
    uint32_t cp;
    uint8_t c = static_cast<uint8_t>(s[i]);
    int extra;
    if (c < 0x80) {
      cp = c;
      extra = 0;
    } else if ((c & 0xE0) == 0xC0) {
      cp = c & 0x1F;
      extra = 1;
    } else if ((c & 0xF0) == 0xE0) {
      cp = c & 0x0F;
      extra = 2;
    } else if ((c & 0xF8) == 0xF0) {
      cp = c & 0x07;
      extra = 3;
    } else {
      cp = 0xFFFD;
      extra = 0;
    }
    i++;
    for (int k = 0; k < extra; k++, i++) {
      if (i >= s.size() || (static_cast<uint8_t>(s[i]) & 0xC0) != 0x80) {
        cp = 0xFFFD;
        break;
      }
      cp = (cp << 6) | (static_cast<uint8_t>(s[i]) & 0x3F);
    }
    if (cp >= 0x10000) {
      cp -= 0x10000;
      out.push_back(static_cast<uint16_t>(0xD800 + (cp >> 10)));
      out.push_back(static_cast<uint16_t>(0xDC00 + (cp & 0x3FF)));
    } else {
      out.push_back(static_cast<uint16_t>(cp));
    }
  }
  return out;
}

static void AppendUtf8(uint32_t cp, std::string* out) {
  if (cp < 0x80) {
    out->push_back(static_cast<char>(cp));
  } else if (cp < 0x800) {
    out->push_back(static_cast<char>(0xC0 | (cp >> 6)));
    out->push_back(static_cast<char>(0x80 | (cp & 0x3F)));
  } else if (cp < 0x10000) {
    out->push_back(static_cast<char>(0xE0 | (cp >> 12)));
    out->push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
    out->push_back(static_cast<char>(0x80 | (cp & 0x3F)));
  } else {
    out->push_back(static_cast<char>(0xF0 | (cp >> 18)));
    out->push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
    out->push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
    out->push_back(static_cast<char>(0x80 | (cp & 0x3F)));
  }
}

std::string Utf16ToUtf8(const std::vector<uint32_t>& units) {
  std::string out;
  for (size_t i = 0; i < units.size(); i++) {
    uint32_t u = units[i] & 0xFFFF;
    if (u >= 0xD800 && u < 0xDC00 && i + 1 < units.size()) {
      uint32_t lo = units[i + 1] & 0xFFFF;
      if (lo >= 0xDC00 && lo < 0xE000) {
        AppendUtf8(0x10000 + ((u - 0xD800) << 10) + (lo - 0xDC00), &out);
        i++;
        continue;
      }
    }
    if (u >= 0xD800 && u < 0xE000) { u = 0xFFFD; }
    AppendUtf8(u, &out);
  }
  return out;
}

}  // namespace tylo::pb
