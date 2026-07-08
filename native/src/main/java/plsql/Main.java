package plsql;

import java.io.*;
import java.nio.charset.StandardCharsets;
import org.antlr.v4.runtime.*;
import org.antlr.v4.runtime.tree.*;

/**
 * Batch extractor. Reads length-prefixed records from stdin and writes one JSON
 * line per record to stdout. Python owns preprocessing and sends the already
 * preprocessed source.
 *
 * Input per record:   "<byteLen>\t<path>\n" followed by <byteLen> UTF-8 bytes.
 * Output per record:  {"path":"...","unit":{...}}\n   (unit = the structural index)
 *
 * One JVM invocation handles the whole batch, so JVM startup is amortised.
 */
public class Main {
    public static void main(String[] args) throws Exception {
        InputStream in = new BufferedInputStream(System.in);
        Writer out = new BufferedWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8));
        String header;
        while ((header = readLine(in)) != null) {
            if (header.isEmpty()) break;
            int tab = header.indexOf('\t');
            int len = Integer.parseInt(header.substring(0, tab));
            String path = header.substring(tab + 1);
            byte[] buf = new byte[len];
            readFully(in, buf);
            String source = new String(buf, StandardCharsets.UTF_8);
            String unit;
            try {
                unit = extract(source);
            } catch (Throwable t) {
                unit = "{\"packages\":[],\"routines\":[],\"table_columns\":{}}";
            }
            out.write("{\"path\":" + Json.str(path) + ",\"unit\":" + unit + "}\n");
            out.flush();
        }
        out.flush();
    }

    static String extract(String source) {
        PlSqlLexer lexer = new PlSqlLexer(CharStreams.fromString(source));
        lexer.removeErrorListeners();
        CommonTokenStream tokens = new CommonTokenStream(lexer);
        PlSqlParser parser = new PlSqlParser(tokens);
        parser.removeErrorListeners();
        PlSqlParser.Sql_scriptContext tree = parser.sql_script();
        Extractor ex = new Extractor();
        ParseTreeWalker.DEFAULT.walk(ex, tree);
        return ex.unitJson();
    }

    /** Read bytes up to (not including) '\n'; decode UTF-8. Null at immediate EOF. */
    static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        int c = in.read();
        if (c == -1) return null;
        while (c != -1 && c != '\n') { b.write(c); c = in.read(); }
        return new String(b.toByteArray(), StandardCharsets.UTF_8);
    }

    static void readFully(InputStream in, byte[] buf) throws IOException {
        int off = 0;
        while (off < buf.length) {
            int n = in.read(buf, off, buf.length - off);
            if (n < 0) throw new EOFException("unexpected EOF");
            off += n;
        }
    }
}
