package app.pindown;

import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;
import org.json.JSONArray;
import org.json.JSONObject;

/** The phone without Android, for tests/test_board.py: Link and Board are the real ones, around them is what HelpService.talk does.
 *  Arguments: the pairing code. Orders come line by line ("look 2", "pause ID", "go"); what happens is printed, one JSON each. */
final class Talker {
    static synchronized void say(JSONObject o) { System.out.println(o); }

    public static void main(String[] a) throws Exception {
        Keys k = new Keys(a[0]);
        ExecutorService crew = Executors.newCachedThreadPool();
        ServerSocket server = new ServerSocket(0, 9, InetAddress.getByName("127.0.0.1"));
        Board b = Board.of(Keys.hex(k.id));
        Board.lang = "zh";
        Board.ear = new Board.Ear() {
            @Override public void changed(Board x, List<Board.End> ends) {
                try {
                    JSONArray jobs = new JSONArray(), over = new JSONArray();
                    for (Board.Job j : x.jobs) jobs.put(new JSONObject().put("id", j.id).put("title", j.title).put("state", j.state).put("done", j.done).put("size", j.size)
                            .put("speed", j.speed).put("left", j.left).put("error", j.error).put("can", j.can() == null ? "" : j.can()));
                    for (Board.End e : ends) over.put(new JSONObject().put("title", e.title).put("good", e.good).put("count", e.count).put("error", e.error));
                    say(new JSONObject().put("board", x.state).put("here", x.connected()).put("jobs", jobs).put("ends", over).put("pause", x.pausable).put("go", x.resumable));
                } catch (Exception e) { e.printStackTrace(); }
            }
            @Override public void knock(Board x) { try { say(new JSONObject().put("knock", x.wish())); } catch (Exception e) { e.printStackTrace(); } }
            @Override public void work(Runnable r) { crew.execute(r); }
        };
        say(new JSONObject().put("port", server.getLocalPort()));
        crew.execute(() -> {
            while (true) {
                Socket s;
                try { s = server.accept(); } catch (IOException e) { return; }
                crew.execute(() -> {
                    try (Socket t = s) {
                        Link link = new Link(t.getInputStream(), t.getOutputStream(), Collections.singletonList(k));
                        while (true) {
                            JSONObject q = link.request();
                            if (q.optString("do").equals("board")) { b.hold(link, t, q); return; }
                            if (q.optString("do").equals("hello")) b.told(q);
                            link.reply(new JSONObject().put("id", "phone1").put("name", "Java").put("no", "").put("links", 0).put("files", true).put("giving", 0).put("board", b.wish()));
                        }
                    } catch (Exception e) { /* it has hung up */ }
                });
            }
        });
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
        for (String line; (line = in.readLine()) != null; ) {
            String[] w = line.trim().split(" ");
            if (w[0].equals("look")) Board.look(Integer.parseInt(w[1]));
            else if (w[0].equals("drop")) Board.hangUp();
            else b.order(w[0], w.length > 1 ? w[1] : null);
        }
        System.exit(0);
    }
}
