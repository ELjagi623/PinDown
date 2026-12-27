package org.json;

import java.util.*;

public class JSONArray {
    final List<Object> all = new ArrayList<>();
    public int length() { return all.size(); }
    public JSONArray put(Object o) { all.add(o); return this; }
    public Object opt(int i) { return i < 0 || i >= all.size() ? null : all.get(i); }
    public JSONObject optJSONObject(int i) { return opt(i) instanceof JSONObject ? (JSONObject) opt(i) : null; }
    @Override public String toString() { return JSONObject.write(this); }
}
