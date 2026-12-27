package org.json;

import java.util.*;

/** As much of Android's JSON as Link.java and Board.java need, because the one in the SDK is empty. Only for tests/test_board.py. */
public class JSONObject {
    final Map<String, Object> all = new LinkedHashMap<>();

    public JSONObject() { }
    public JSONObject(String s) throws JSONException {
        Reader r = new Reader(s);
        Object o = r.value();
        if (!(o instanceof JSONObject)) throw new JSONException("no object");
        all.putAll(((JSONObject) o).all);
    }

    public JSONObject put(String k, Object v) throws JSONException { all.put(k, v); return this; }
    public JSONObject put(String k, int v) throws JSONException { return put(k, (Object) v); }
    public JSONObject put(String k, long v) throws JSONException { return put(k, (Object) v); }
    public JSONObject put(String k, boolean v) throws JSONException { return put(k, (Object) v); }
    public boolean has(String k) { return all.containsKey(k); }
    public Object opt(String k) { return all.get(k); }
    public String optString(String k) { Object o = opt(k); return o == null ? "" : o.toString(); }
    public long optLong(String k) { return opt(k) instanceof Number ? ((Number) opt(k)).longValue() : 0; }
    public int optInt(String k) { return optInt(k, 0); }
    public int optInt(String k, int or) { return opt(k) instanceof Number ? ((Number) opt(k)).intValue() : or; }
    public boolean optBoolean(String k) { return Boolean.TRUE.equals(opt(k)); }
    public JSONArray optJSONArray(String k) { return opt(k) instanceof JSONArray ? (JSONArray) opt(k) : null; }
    public JSONObject optJSONObject(String k) { return opt(k) instanceof JSONObject ? (JSONObject) opt(k) : null; }
    @Override public String toString() { return write(this); }

    static String write(Object o) {
        if (o == null) return "null";
        StringJoiner j;
        if (o instanceof JSONObject) {
            j = new StringJoiner(",", "{", "}");
            for (Map.Entry<String, Object> e : ((JSONObject) o).all.entrySet()) j.add(write(e.getKey()) + ":" + write(e.getValue()));
        } else if (o instanceof JSONArray) {
            j = new StringJoiner(",", "[", "]");
            for (Object x : ((JSONArray) o).all) j.add(write(x));
        } else if (o instanceof String) {
            StringBuilder b = new StringBuilder("\"");
            for (char c : ((String) o).toCharArray()) b.append(c < 32 || c > 126 || c == '"' || c == '\\' ? String.format("\\u%04x", (int) c) : String.valueOf(c));
            return b.append('"').toString();
        } else return o.toString();
        return j.toString();
    }

    private static final class Reader {
        final String s;
        int at;
        Reader(String s) { this.s = s; }
        char next() { while (Character.isWhitespace(s.charAt(at))) at++; return s.charAt(at); }

        Object value() throws JSONException {
            char c = next();
            if (c == '{') {
                JSONObject o = new JSONObject();
                for (at++; next() != '}'; ) {
                    if (s.charAt(at) == ',') { at++; next(); }
                    String k = (String) value();
                    next(); at++;
                    o.all.put(k, value());
                }
                at++;
                return o;
            }
            if (c == '[') {
                JSONArray a = new JSONArray();
                for (at++; next() != ']'; ) { if (s.charAt(at) == ',') at++; a.put(value()); }
                at++;
                return a;
            }
            if (c == '"') {
                StringBuilder b = new StringBuilder();
                for (at++; s.charAt(at) != '"'; at++) {
                    if (s.charAt(at) != '\\') { b.append(s.charAt(at)); continue; }
                    char e = s.charAt(++at);
                    if (e == 'u') { b.append((char) Integer.parseInt(s.substring(at + 1, at + 5), 16)); at += 4; }
                    else b.append(e == 'n' ? '\n' : e == 't' ? '\t' : e == 'r' ? '\r' : e == 'b' ? '\b' : e == 'f' ? '\f' : e);
                }
                at++;
                return b.toString();
            }
            int from = at;
            while (at < s.length() && ",]} \n".indexOf(s.charAt(at)) < 0) at++;
            String w = s.substring(from, at);
            if (w.equals("true") || w.equals("false")) return w.equals("true");
            if (w.equals("null")) return null;
            try { return w.matches("-?\\d+") ? (Object) Long.parseLong(w) : (Object) Double.parseDouble(w); }
            catch (NumberFormatException e) { throw new JSONException(w); }
        }
    }
}
