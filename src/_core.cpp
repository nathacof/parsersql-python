// The layer between Python and ParserSQL. The rules it keeps are in README.md.
#include <nanobind/nanobind.h>
#include <nanobind/stl/shared_ptr.h>
#include <nanobind/stl/string.h>

#include <cstring>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "sql_parser/digest.h"
#include "sql_parser/emitter.h"
#include "sql_parser/parser.h"

#include "names.inc"

namespace nb = nanobind;
using namespace nb::literals;
using namespace sql_parser;

namespace {

struct LimitError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

struct Options {
    bool mysql;
    bool ansi_quotes;
    bool backslash_escapes;
    bool standard_conforming_strings;
    size_t max_memory;
};

// Bytes that aren't UTF-8 survive a round trip as lone surrogates.
nb::object to_str(StringRef ref) {
    if (!ref.ptr) return nb::none();
    PyObject* text = PyUnicode_DecodeUTF8(ref.ptr, ref.len, "surrogateescape");
    if (!text) throw nb::python_error();
    return nb::steal(text);
}

nb::object to_str(const std::string& text) {
    return to_str(StringRef{text.data(), static_cast<uint32_t>(text.size())});
}

// Owns everything a tree points into: the SQL text and the parser's memory.
class Tree {
public:
    Tree(std::string sql, size_t max_memory) : sql_(std::move(sql)), max_memory_(max_memory) {}
    virtual ~Tree() = default;
    Tree(const Tree&) = delete;
    Tree& operator=(const Tree&) = delete;

    virtual std::string emit(const AstNode* node) const = 0;

    const ParseResult& result() const { return result_; }

    // Where in the SQL `ref` starts, or -1 when it isn't part of the SQL.
    int64_t offset_of(StringRef ref) const {
        const auto base = reinterpret_cast<uintptr_t>(sql_.data());
        const auto at = reinterpret_cast<uintptr_t>(ref.ptr);
        if (!ref.ptr || at < base || at > base + sql_.size()) return -1;
        return static_cast<int64_t>(at - base);
    }

    // Where unread text begins, or -1 when only spaces and semicolons are left.
    int64_t unread() const {
        const int64_t at = offset_of(result_.remaining);
        if (at < 0) return -1;
        return sql_.find_first_not_of("; \t\r\n\f\v", static_cast<size_t>(at)) == std::string::npos ? -1 : at;
    }

    bool complete() const {
        if (result_.status != ParseResult::OK || result_.stmt_type == StmtType::UNKNOWN) return false;
        return result_.full_input || (!result_.remaining.empty() && unread() < 0);
    }

    // The library knows /*! but not MariaDB's /*M!. A string can contain the same
    // characters, so this can say yes too often, never too seldom.
    bool executable_comments() const {
        return result_.has_executable_comments ||
               (result_.has_comments && sql_.find("/*M!") != std::string::npos);
    }

protected:
    std::string sql_;
    size_t max_memory_;
    ParseResult result_;
};

template <Dialect D>
ParserConfig config_for(const Options& options) {
    ParserConfig config;
    config.arena_block_size = 4096;
    config.arena_max_size = options.max_memory;
    config.mysql_ansi_quotes = options.ansi_quotes;
    config.mysql_backslash_escapes = options.backslash_escapes;
    config.pg_standard_conforming_strings = options.standard_conforming_strings;
    return config;
}

// Text output gets an arena of its own, so a full parser can't make it fail. An
// arena that is exhausted returns no text and no error, so ask it.
std::string take(const Arena& arena, StringRef text) {
    if (arena.exhausted() || (!text.ptr && text.len)) throw LimitError("SQL output memory limit exceeded");
    return text.ptr ? std::string(text.ptr, text.len) : std::string();
}

template <Dialect D>
class TreeOf final : public Tree {
public:
    TreeOf(std::string sql, const Options& options)
        : Tree(std::move(sql), options.max_memory), parser_(config_for<D>(options)) {
        result_ = parser_.parse(sql_.data(), sql_.size());
    }

    std::string emit(const AstNode* node) const override {
        Arena arena(4096, max_memory_ + 16 * sql_.size());
        Emitter<D> emitter(arena);
        emitter.emit(node);
        return take(arena, emitter.result());
    }

private:
    Parser<D> parser_;
};

struct Node {
    std::shared_ptr<Tree> tree;
    const AstNode* node;
};

struct DigestOutput {
    std::string text;
    uint64_t hash;
    bool from_tree;
    bool complete;
};

template <Dialect D>
std::optional<size_t> first_error(const std::string& sql, const Options& options) {
    Tokenizer<D> tokens;
    tokens.set_mysql_backslash_escapes(options.backslash_escapes);
    tokens.reset(sql.data(), sql.size());
    while (true) {
        const Token token = tokens.next_token();
        if (tokens.has_error()) {
            const StringRef source = tokens.error_source();
            const char* at = source.ptr ? source.ptr : token.source.ptr;
            if (at && at >= sql.data() && at <= sql.data() + sql.size()) return static_cast<size_t>(at - sql.data());
            return 0;
        }
        if (token.type == TokenType::TK_EOF) return std::nullopt;
    }
}

template <Dialect D>
DigestOutput digest_tokens(const std::string& sql, const Options& options) {
    size_t length = sql.size();
    bool complete = true;
    // An unfinished string is written out as it is, value and all. Stop before it.
    while (true) {
        const std::string part = sql.substr(0, length);
        Arena arena(4096, options.max_memory + 16 * length);
        Digest<D> digest(arena);
        digest.set_mysql_backslash_escapes(options.backslash_escapes);
        DigestTrace trace;
        const DigestResult result = digest.compute(part.data(), part.size(), trace);
        const std::string text = take(arena, result.normalized);
        if (trace.errors) {
            complete = false;
            const size_t at = first_error<D>(part, options).value_or(0);
            if (at < length) {
                length = at;
                continue;
            }
            return {std::string(), FnvHash().finish(), false, false};
        }
        if (part.find_first_not_of("; \t\r\n\f\v", trace.consumed) != std::string::npos) complete = false;
        // Nothing left, as for a comment that only the server runs: all of these share one hash.
        if (text.empty()) complete = false;
        return {text, result.hash, false, complete};
    }
}

template <Dialect D>
DigestOutput digest_as(const std::string& sql, const Options& options, bool tokens_only) {
    if (!tokens_only) {
        const TreeOf<D> tree(sql, options);
        if (tree.complete() && tree.result().ast) {
            Arena arena(4096, options.max_memory + 16 * sql.size());
            const DigestResult result = Digest<D>(arena).compute(tree.result().ast);
            return {take(arena, result.normalized), result.hash, true, true};
        }
    }
    return digest_tokens<D>(sql, options);
}

nb::object digest_tuple(const std::string& sql, const Options& options, bool tokens_only) {
    const DigestOutput out = options.mysql ? digest_as<Dialect::MySQL>(sql, options, tokens_only)
                                           : digest_as<Dialect::PostgreSQL>(sql, options, tokens_only);
    return nb::make_tuple(to_str(out.text), out.hash, out.from_tree, out.complete);
}

std::string sql_bytes(nb::handle sql, const Options& options) {
    char* data;
    Py_ssize_t size;
    nb::object bytes;
    if (PyUnicode_Check(sql.ptr())) {
        bytes = nb::steal(PyUnicode_AsEncodedString(sql.ptr(), "utf-8", "surrogateescape"));
        if (!bytes.is_valid()) throw nb::python_error();
    } else if (PyBytes_Check(sql.ptr())) {
        bytes = nb::borrow(sql);
    } else {
        throw nb::type_error("sql must be str or bytes");
    }
    if (PyBytes_AsStringAndSize(bytes.ptr(), &data, &size)) throw nb::python_error();
    // MySQL reads one NUL at the very end as the end of the statement. Some clients send one.
    if (options.mysql && size > 0 && data[size - 1] == '\0') --size;
    return std::string(data, static_cast<size_t>(size));
}

nb::list children_of(const Node& node) {
    nb::list result;
    for (const AstNode* child = node.node->first_child; child; child = child->next_sibling)
        result.append(nb::cast(Node{node.tree, child}));
    return result;
}

// The parser bounds the depth of a tree (kMaxAstDepth), so this can recurse.
nb::dict to_dict(const AstNode* node) {
    nb::dict result;
    result["type"] = name_of(node->type);
    result["value"] = to_str(node->value());
    nb::list children;
    for (const AstNode* child = node->first_child; child; child = child->next_sibling) children.append(to_dict(child));
    result["children"] = children;
    return result;
}

}  // namespace

NB_MODULE(_core, m) {
    nb::exception<LimitError>(m, "OutputLimitError", PyExc_MemoryError);

    nb::class_<Options>(m, "Options")
        .def(nb::init<bool, bool, bool, bool, size_t>(), "mysql"_a, "ansi_quotes"_a, "backslash_escapes"_a,
             "standard_conforming_strings"_a, "max_memory"_a);

    nb::class_<Node>(m, "Node", "One node of a parsed statement. Read-only.")
        .def_prop_ro("type", [](const Node& n) { return name_of(n.node->type); })
        .def_prop_ro("value", [](const Node& n) { return to_str(n.node->value()); })
        .def_prop_ro("source", [](const Node& n) { return to_str(n.node->source()); },
                     "The text as it was written, or None when the parser didn't keep it.")
        .def_prop_ro("flags", [](const Node& n) { return n.node->flags; })
        .def_prop_ro("children", &children_of)
        .def("sql", [](const Node& n) { return to_str(n.tree->emit(n.node)); }, "Write this node as SQL.")
        .def("to_dict", [](const Node& n) { return to_dict(n.node); })
        .def("__eq__", [](const Node& a, nb::handle b) {
            return nb::isinstance<Node>(b) && nb::cast<const Node&>(b).node == a.node;
        }, nb::arg().none())
        .def("__hash__", [](const Node& n) { return reinterpret_cast<uintptr_t>(n.node) >> 4; })
        // No value here: a repr ends up in logs, and a value can be a password.
        .def("__repr__", [](const Node& n) { return std::string("<Node ") + name_of(n.node->type) + ">"; });

    nb::class_<Tree>(m, "Tree")
        .def_prop_ro("type", [](const Tree& t) { return name_of(t.result().stmt_type); })
        .def_prop_ro("complete", &Tree::complete)
        .def_prop_ro("limit_exceeded", [](const Tree& t) { return t.result().limit_exceeded(); })
        .def_prop_ro("message", [](const Tree& t) { return to_str(t.result().error.message); })
        .def_prop_ro("error_offset", [](const Tree& t) { return t.result().error.offset; })
        .def_prop_ro("unread", &Tree::unread)
        .def_prop_ro("remaining", [](const Tree& t) { return t.unread() < 0 ? nb::none() : to_str(t.result().remaining); })
        .def_prop_ro("has_executable_comments", &Tree::executable_comments);

    m.def("parse", [](nb::handle sql, const Options& options) -> std::shared_ptr<Tree> {
        if (options.mysql) return std::make_shared<TreeOf<Dialect::MySQL>>(sql_bytes(sql, options), options);
        return std::make_shared<TreeOf<Dialect::PostgreSQL>>(sql_bytes(sql, options), options);
    }, "sql"_a, "options"_a);
    m.def("root", [](std::shared_ptr<Tree> tree) -> nb::object {
        if (!tree->result().ast) return nb::none();
        return nb::cast(Node{tree, tree->result().ast});
    }, "tree"_a);
    m.def("digest", [](nb::handle sql, const Options& options, bool tokens_only) {
        return digest_tuple(sql_bytes(sql, options), options, tokens_only);
    }, "sql"_a, "options"_a, "tokens_only"_a);
}
