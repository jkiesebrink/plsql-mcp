package plsql;

import java.util.List;

/** Minimal JSON emitter (writing only; we control the schema). */
final class Json {
    static String str(String s) {
        if (s == null) return "null";
        StringBuilder b = new StringBuilder(s.length() + 2);
        b.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"':  b.append("\\\""); break;
                case '\\': b.append("\\\\"); break;
                case '\n': b.append("\\n"); break;
                case '\r': b.append("\\r"); break;
                case '\t': b.append("\\t"); break;
                default:
                    if (c < 0x20) b.append(String.format("\\u%04x", (int) c));
                    else b.append(c);
            }
        }
        return b.append('"').toString();
    }

    static String bool(boolean v) { return v ? "true" : "false"; }

    static String arrStr(List<String> items) {
        StringBuilder b = new StringBuilder("[");
        for (int i = 0; i < items.size(); i++) {
            if (i > 0) b.append(',');
            b.append(str(items.get(i)));
        }
        return b.append(']').toString();
    }

    static String arrRaw(List<String> jsonItems) {
        StringBuilder b = new StringBuilder("[");
        for (int i = 0; i < jsonItems.size(); i++) {
            if (i > 0) b.append(',');
            b.append(jsonItems.get(i));
        }
        return b.append(']').toString();
    }
}
