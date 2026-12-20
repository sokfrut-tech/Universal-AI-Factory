const std = @import("std");

const MAX_DOCUMENT_BYTES: usize = 2 * 1024 * 1024;
const MAX_JSON_DEPTH: usize = 64;

fn preflight(input: []const u8) !void {
    if (input.len > MAX_DOCUMENT_BYTES) return error.DocumentTooLarge;
    if (std.mem.startsWith(u8, input, "\xEF\xBB\xBF")) return error.Utf8Bom;

    var depth: usize = 0;
    var in_string = false;
    var escaped = false;
    for (input) |byte| {
        if (in_string) {
            if (escaped) {
                escaped = false;
            } else if (byte == '\\') {
                escaped = true;
            } else if (byte == '"') {
                in_string = false;
            }
            continue;
        }
        if (byte == '"') {
            in_string = true;
        } else if (byte == '{' or byte == '[') {
            depth += 1;
            // Root container is counted as one; the shared contract permits
            // 64 nested levels below the root.
            if (depth > MAX_JSON_DEPTH + 1) return error.JsonDepthExceeded;
        } else if (byte == '}' or byte == ']') {
            if (depth > 0) depth -= 1;
        }
    }
}

fn parseStrict(allocator: std.mem.Allocator, input: []const u8) !bool {
    try preflight(input);
    var parsed = try std.json.parseFromSlice(
        std.json.Value,
        allocator,
        input,
        .{
            .duplicate_field_behavior = .@"error",
            .max_value_len = MAX_DOCUMENT_BYTES,
        },
    );
    defer parsed.deinit();
    return parsed.value == .object;
}

fn fixtureString(object: std.json.Value, key: []const u8) ?[]const u8 {
    const value = object.object.get(key) orelse return null;
    return if (value == .string) value.string else null;
}

test "shared Rust and Python parser fixtures" {
    const allocator = std.testing.allocator;
    const fixture_bytes = @embedFile("../rust-parser-conformance/parser-cases.json");
    var fixtures = try std.json.parseFromSlice(std.json.Value, allocator, fixture_bytes, .{
        .duplicate_field_behavior = .@"error",
    });
    defer fixtures.deinit();

    const cases = fixtures.value.object.get("cases").?.array;
    for (cases.items) |case| {
        const id = fixtureString(case, "id").?;
        const expected = case.object.get("accept").?.bool;
        var raw_owned: ?[]u8 = null;
        defer if (raw_owned) |bytes| allocator.free(bytes);

        const input = if (fixtureString(case, "raw")) |raw|
            raw
        else if (fixtureString(case, "hex")) |hex| blk: {
            const bytes = try allocator.alloc(u8, hex.len / 2);
            raw_owned = bytes;
            var index: usize = 0;
            while (index < hex.len) : (index += 2) {
                bytes[index / 2] = try std.fmt.parseInt(u8, hex[index .. index + 2], 16);
            }
            break :blk bytes;
        } else {
            return error.InvalidFixture;
        };

        const actual = parseStrict(allocator, input) catch false;
        try std.testing.expectEqual(expected, actual);
        std.debug.print("fixture {s}: {s}\n", .{ id, if (actual) "accept" else "reject" });
    }
}
