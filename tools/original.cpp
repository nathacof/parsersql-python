// The original library with no Python around it, for tests/compare_original.py.
// Reads one hex-encoded statement a line. Writes: complete, type number, SQL in hex, tree hash, words hash.
#include <cstdio>
#include <iostream>
#include <string>

#include "sql_parser/digest.h"
#include "sql_parser/emitter.h"
#include "sql_parser/parser.h"

using namespace sql_parser;

static std::string unhex(const std::string& in) {
    std::string out;
    for (size_t i = 0; i + 1 < in.size(); i += 2) out.push_back(static_cast<char>(std::stoi(in.substr(i, 2), nullptr, 16)));
    return out;
}

template <Dialect D>
void run() {
    std::string line;
    while (std::getline(std::cin, line)) {
        const std::string sql = unhex(line);
        Parser<D> parser;
        const ParseResult result = parser.parse(sql.data(), sql.size());
        const bool complete = result.ok() && result.full_input && result.stmt_type != StmtType::UNKNOWN;
        std::printf("%d %d ", complete, static_cast<int>(result.stmt_type));
        Arena arena(65536, 1 << 28);
        if (complete && result.ast) {
            Emitter<D> emitter(arena);
            emitter.emit(result.ast);
            const StringRef text = emitter.result();
            for (uint32_t i = 0; i < text.len; ++i) std::printf("%02x", static_cast<unsigned char>(text.ptr[i]));
            std::printf(" %llu", static_cast<unsigned long long>(Digest<D>(arena).compute(result.ast).hash));
        } else {
            std::printf("- 0");
        }
        DigestTrace trace;
        const DigestResult words = Digest<D>(arena).compute(sql.data(), sql.size(), trace);
        std::printf(" %d %llu\n", trace.errors, static_cast<unsigned long long>(words.hash));
    }
}

int main(int argc, char** argv) {
    if (argc > 1 && std::string(argv[1]) == "postgresql") run<Dialect::PostgreSQL>();
    else run<Dialect::MySQL>();
}
