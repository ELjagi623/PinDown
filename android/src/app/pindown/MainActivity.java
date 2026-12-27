package app.pindown;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.bluetooth.BluetoothAdapter;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.*;
import android.provider.Settings;
import android.text.*;
import android.view.*;
import android.view.inputmethod.InputMethodManager;
import android.widget.*;
import java.util.*;

/** The only screen: is the phone waiting or helping, and what is still missing for it to work. */
public class MainActivity extends Activity {
    private Look look;
    private WaterView water;
    private TextView title, sub, version;
    private LinearLayout needs, pairing, typing, meeting, paired;
    private TextView digits, type, address, yes;
    private EditText code;
    private final Handler main = new Handler(Looper.getMainLooper());
    private long passed, at;
    private String asked = "", listed = "";
    private Downloads downloads;
    private boolean adding, typed;                          // for another computer; with a code instead of the digits
    private long failed;                                    // when a pairing did not work out

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        look = new Look(this);
        Window w = getWindow();
        w.setStatusBarColor(Look.BG); w.setNavigationBarColor(Look.BG);
        if (!Look.dark) w.getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);

        LinearLayout page = look.column();
        page.setPadding(look.dp(20), look.dp(18), look.dp(20), look.dp(24));
        page.setGravity(Gravity.CENTER_HORIZONTAL);
        page.addView(look.words("PinDown", 22, Look.INK, look.bold), look.wide());
        water = new WaterView(this, look.bold);
        page.addView(water, look.gap(new LinearLayout.LayoutParams(look.dp(264), look.dp(264)), 8));
        title = look.words("", 24, Look.INK, look.bold);
        title.setGravity(Gravity.CENTER);
        page.addView(title, look.gap(look.wide(), 2));
        sub = look.words("", 15, Look.SOFT, look.text);
        sub.setGravity(Gravity.CENTER);
        page.addView(sub, look.gap(look.wide(), 4));

        needs = look.box();
        page.addView(needs, look.gap(look.wide(), 24));

        meeting = look.column();
        digits = look.words("", 44, Look.INK, look.bold);
        digits.setGravity(Gravity.CENTER);
        digits.setLetterSpacing(.06f);
        digits.setFontFeatureSettings("tnum");
        meeting.addView(digits, look.wide());
        LinearLayout both = new LinearLayout(this);
        TextView no = look.button(getString(R.string.cancel), false);
        no.setTextSize(16);
        no.setOnClickListener(v -> { if (Meeting.now != null) Meeting.now.answer(false); draw(); });
        both.addView(no, new LinearLayout.LayoutParams(0, look.dp(48), 1));
        yes = look.button(getString(R.string.match), true);
        yes.setOnClickListener(v -> { if (Meeting.now != null) Meeting.now.answer(true); draw(); });
        LinearLayout.LayoutParams right = new LinearLayout.LayoutParams(0, look.dp(48), 1);
        right.leftMargin = look.dp(10);
        both.addView(yes, right);
        meeting.addView(both, look.gap(look.wide(), 14));
        page.addView(meeting, look.gap(look.wide(), 20));

        pairing = look.column();
        address = look.words("", 13, Look.SOFT, look.text);
        address.setGravity(Gravity.CENTER);
        pairing.addView(address, look.wide());
        type = look.button(getString(R.string.type_code), false);
        type.setOnClickListener(v -> { typed = true; draw(); code.requestFocus(); });
        pairing.addView(type, look.gap(new LinearLayout.LayoutParams(-1, look.dp(48)), 16));
        typing = look.column();
        pairing.addView(typing, look.gap(look.wide(), 12));
        code = new EditText(this);
        code.setHint("XXXX-XXXX-XXXX-XXXX");
        code.setTextSize(18); code.setTextColor(Look.INK); code.setHintTextColor(Look.SOFT); code.setTypeface(look.face);
        code.setGravity(Gravity.CENTER);
        code.setSingleLine();
        code.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS | InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD);
        code.setFilters(new InputFilter[]{new InputFilter.AllCaps(), new InputFilter.LengthFilter(22)});
        code.setBackground(look.round(Look.FILL, 12));
        code.setPadding(look.dp(12), look.dp(13), look.dp(12), look.dp(13));
        code.setOnEditorActionListener((v, a, e) -> { pair(); return true; });
        typing.addView(code, look.wide());
        TextView go = look.button(getString(R.string.pair), true);
        go.setOnClickListener(v -> pair());
        typing.addView(go, look.gap(new LinearLayout.LayoutParams(-1, look.dp(48)), 10));
        page.addView(pairing, look.gap(look.wide(), 24));

        downloads = new Downloads(this, look);
        page.addView(downloads.view, look.gap(look.wide(), 24));

        paired = look.box();
        page.addView(paired, look.gap(look.wide(), 16));
        version = look.words("", 13, Look.SOFT, look.text);
        version.setGravity(Gravity.CENTER);
        page.addView(version, look.gap(look.wide(), 18));
        version.setText(getString(R.string.version, Update.version(this)));

        ScrollView s = new ScrollView(this);
        s.setBackgroundColor(Look.BG);
        s.setFillViewport(true);
        s.setVerticalScrollBarEnabled(false);
        s.addView(page);
        s.setOnApplyWindowInsetsListener((v, i) -> { v.setPadding(0, i.getSystemWindowInsetTop(), 0, i.getSystemWindowInsetBottom()); return i.consumeSystemWindowInsets(); });
        if (Build.VERSION.SDK_INT >= 30) w.setDecorFitsSystemWindows(false);
        setContentView(s);
    }

    @Override protected void onResume() {
        super.onResume();
        Meeting.open = adding || Store.keys(this).isEmpty();
        HelpService.front = true;
        if (HelpService.self == null) HelpService.start(this); else { HelpService.self.hear(); HelpService.self.eye(); }
        downloads.opened();
        passed = HelpService.passed; at = SystemClock.elapsedRealtime();
        asked = listed = "";
        poll.run();
        Update.look(this, 3600000);
        if ("update".equals(getIntent().getAction()) || Store.all(this).getBoolean("update_wanted", false) && getPackageManager().canRequestPackageInstalls()) {
            setIntent(new Intent());
            Update.install(this);
        } else Store.all(this).edit().remove("update_wanted").apply();
    }

    @Override protected void onNewIntent(Intent i) { super.onNewIntent(i); setIntent(i); }

    @Override protected void onPause() {
        super.onPause();
        main.removeCallbacks(poll);
        HelpService.front = false;
        if (HelpService.self != null) HelpService.self.eye();
        if (Meeting.busy()) return;                         // a look at another app while the digits are compared
        Meeting.open = false;
        if (!HelpService.needed(this)) stopService(new Intent(this, HelpService.class));        // it was only there to be found, or for the list
        else if (HelpService.self != null) HelpService.self.hear();
    }

    private final Runnable poll = new Runnable() {
        @Override public void run() { draw(); main.postDelayed(this, 700); }
    };

    private void draw() {
        long now = SystemClock.elapsedRealtime(), sum = HelpService.passed;
        double speed = now - at < 100 ? 0 : Math.max(sum - passed, 0) * 1000.0 / (now - at);
        if (now - at > 1200) { passed += (sum - passed) / 2; at += (now - at) / 2; }     // over the last second or so
        List<Keys> known = Store.keys(this);
        boolean any = !known.isEmpty(), yes = Store.on(this), busy = speed > 20000 && HelpService.open.get() > 0;
        HelpService s = HelpService.self;
        Meeting m = Meeting.now;
        if (m != null && m.state >= Meeting.DONE) {
            Meeting.now = null;
            if (m.state == Meeting.FAILED) failed = now;
            else {
                adding = typed = false;
                failed = 0;
                if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
                    requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4);
            }
            Meeting.open = adding || Store.keys(this).isEmpty();
            draw();
            return;
        }
        boolean comparing = Meeting.busy();
        long silent = Store.unanswered(this);
        String no = any && yes && !busy && s != null ? s.refusal() : null;
        water.show(busy ? speed : 0, any && yes && no == null && silent < 0);
        title.setText(!any ? R.string.not_paired : !yes ? R.string.off : busy ? R.string.helping : no != null ? R.string.resting : R.string.waiting);
        sub.setText(!any ? R.string.not_paired_note : !yes ? R.string.off_note : busy ? R.string.helping_note : no == null ? R.string.waiting_note
                : no.equals("low") ? R.string.no_battery : no.equals("metered") ? R.string.no_metered : R.string.no_wifi);
        if (comparing) {
            title.setText(m.name.isEmpty() ? getString(R.string.computer) : m.name);
            sub.setText(m.state == Meeting.WAIT ? R.string.wait : R.string.compare);
            digits.setText(m.digits.substring(0, 3) + " " + m.digits.substring(3));
            this.yes.setEnabled(m.state == Meeting.CODE);
            this.yes.setAlpha(m.state == Meeting.CODE ? 1 : .4f);
        } else if (failed > 0 && now - failed < 6000) {
            title.setText(R.string.pair_failed);
            sub.setText(R.string.pair_failed_note);
        } else if (adding) {
            title.setText(R.string.add_computer);
            sub.setText(R.string.not_paired_note);
        } else if (silent >= 0 && no == null && yes) {      // a code was typed in, and no computer has it so far
            title.setText(silent < PATIENCE ? R.string.connecting : R.string.no_answer);
            sub.setText(silent < PATIENCE ? R.string.connecting_note : R.string.no_answer_note);
        }
        meeting.setVisibility(comparing ? View.VISIBLE : View.GONE);
        pairing.setVisibility(comparing || any && !adding ? View.GONE : View.VISIBLE);
        type.setVisibility(typed ? View.GONE : View.VISIBLE);
        typing.setVisibility(typed ? View.VISIBLE : View.GONE);
        String at = s == null || s.wifi == null ? "" : s.wifi.address();
        address.setText(Store.name(this) + (at.isEmpty() ? "" : getString(R.string.comma) + at));

        downloads.view.setVisibility(any && !comparing && !adding ? View.VISIBLE : View.GONE);
        downloads.draw(known);
        List<String> open = any && yes ? missing() : new ArrayList<>();
        org.json.JSONObject news = Update.news(this);
        if (news != null) open.add(0, "update" + news.optString("version") + Update.state);
        if (!asked.equals(open.toString())) {
            asked = open.toString();
            needs.removeAllViews();
            for (String n : open) {
                if (n.startsWith("update")) { needs.addView(offer(news.optString("version"))); continue; }
                LinearLayout r = look.row(getString(n.equals("rights") ? R.string.need_rights : n.equals("storage") ? R.string.need_storage : n.equals("bluetooth") ? R.string.need_bluetooth : R.string.need_background), null);
                TextView b = look.button(getString(n.equals("bluetooth") ? R.string.turn_on : R.string.allow), false);
                b.setOnClickListener(v -> fix(n));
                r.addView(b, new LinearLayout.LayoutParams(-2, look.dp(36)));
                needs.addView(r);
            }
        }

        StringBuilder now_ = new StringBuilder().append(adding).append(Store.links(this).size()).append(Files.waiting(null).size()).append(Files.recent(this)).append(Store.total(this) / 10000000);
        for (Keys k : known) now_.append(k.code).append(k.name).append(state(k));
        if (!listed.contentEquals(now_)) { listed = now_.toString(); list(known, yes); }
        paired.setVisibility(any && !comparing ? View.VISIBLE : View.GONE);
        needs.setVisibility(open.isEmpty() || comparing ? View.GONE : View.VISIBLE);
    }

    private static final long PATIENCE = 40000;             // for a computer that has to answer to a code

    /** How a computer is, in one word. */
    private int state(Keys k) {
        Long met = HelpService.met.get(Keys.hex(k.id));
        if (k.name.isEmpty()) return Store.unanswered(this) < PATIENCE ? R.string.connecting : R.string.no_answer;
        return met != null && SystemClock.elapsedRealtime() - met < 150000 ? R.string.connected : R.string.paired;
    }

    private View offer(String v) {
        boolean loading = Update.state.equals("loading");
        LinearLayout r = look.row(loading ? getString(R.string.update_loading) : Update.state.equals("failed") ? getString(R.string.update_failed) : getString(R.string.update_new, v), null);
        if (!loading) {
            TextView b = look.button(getString(R.string.update), true);
            b.setOnClickListener(x -> { Update.install(this); draw(); });
            r.addView(b, new LinearLayout.LayoutParams(-2, look.dp(36)));
        }
        return r;
    }

    private void list(List<Keys> known, boolean yes) {
        paired.removeAllViews();
        LinearLayout first = look.row(getString(R.string.help), new Toggle(this, yes, getString(R.string.help), now -> {
            Store.all(this).edit().putBoolean("on", now).apply();
            HelpService.restart(this);
        }));
        paired.addView(first);
        paired.addView(tell("tell_progress", R.string.tell_progress, Shade.progress(this)));
        paired.addView(tell("tell_ends", R.string.tell_ends, Shade.ends(this)));
        for (Keys k : known) {
            String name = k.name.isEmpty() ? getString(R.string.computer) : k.name;
            LinearLayout r = look.row(name, look.words(getString(state(k)), 15, Look.SOFT, look.text));
            r.setOnClickListener(v -> new AlertDialog.Builder(this).setTitle(getString(R.string.unpair_title, name))
                    .setPositiveButton(R.string.unpair, (d, i) -> { Store.unpair(this, k); HelpService.restart(this); draw(); })
                    .setNegativeButton(R.string.cancel, null).show());
            paired.addView(r);
        }
        int n = Store.links(this).size();
        if (n > 0) paired.addView(look.row(getString(R.string.links_waiting), look.words(String.valueOf(n), 15, Look.SOFT, look.text)));
        List<Files.Batch> going = Files.waiting(null);
        if (!going.isEmpty()) {
            LinearLayout r = look.row(getString(R.string.files_waiting), look.words(String.valueOf(going.size()), 15, Look.SOFT, look.text));
            r.setOnClickListener(v -> new AlertDialog.Builder(this).setTitle(R.string.files_drop)
                    .setPositiveButton(R.string.files_drop_yes, (d, i) -> { for (Files.Batch b : going) Files.drop(this, b); draw(); }).setNegativeButton(R.string.files_keep, null).show());
            paired.addView(r);
        }
        org.json.JSONArray came = Files.recent(this);                       // what has arrived, and from whom
        for (int i = 0; i < came.length(); i++) {
            org.json.JSONObject o = came.optJSONObject(i);
            LinearLayout r = look.row(o.optString("name"), null), words = look.column();
            TextView name = (TextView) r.getChildAt(0);
            r.removeAllViews();
            name.setSingleLine();
            name.setEllipsize(TextUtils.TruncateAt.MIDDLE);
            words.addView(name, look.wide());
            words.addView(look.words(getString(R.string.files_from, o.optString("from")), 13, Look.SOFT, look.text));
            words.setPadding(0, look.dp(8), 0, look.dp(8));
            r.addView(words, look.wide());
            r.setOnClickListener(v -> { try { startActivity(new Intent(android.app.DownloadManager.ACTION_VIEW_DOWNLOADS)); } catch (RuntimeException e) { /* no app shows them */ } });
            paired.addView(r);
        }
        long t = Store.total(this);
        if (t >= 10000000) paired.addView(look.row(getString(R.string.total), look.words(t < 1e9 ? String.format(Locale.ROOT, "%.0f MB", t / 1e6) : String.format(Locale.ROOT, "%.1f GB", t / 1e9), 15, Look.SOFT, look.text)));
        if (!adding) {
            LinearLayout more = look.row("", null);
            ((TextView) more.getChildAt(0)).setText(R.string.add_computer);
            ((TextView) more.getChildAt(0)).setTextColor(Look.BLUE);
            more.setOnClickListener(v -> {
                adding = Meeting.open = true;
                if (HelpService.self == null) HelpService.start(this); else HelpService.self.hear();
                draw();
            });
            paired.addView(more);
        }
    }

    /** The switch of a notification. */
    private View tell(String key, int label, boolean yes) {
        return look.row(getString(label), new Toggle(this, yes, getString(label), now -> {
            Store.all(this).edit().putBoolean(key, now).apply();
            if (HelpService.self != null) HelpService.self.eye();
            if (!now && key.equals("tell_progress")) for (Keys k : Store.keys(this)) Shade.drop(this, Keys.hex(k.id));
            if (now && Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4);
        }));
    }

    // ---- what the phone has to allow

    private String[] rights() {
        List<String> r = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= 31) { r.add(Manifest.permission.BLUETOOTH_SCAN); r.add(Manifest.permission.BLUETOOTH_CONNECT); r.add(Manifest.permission.BLUETOOTH_ADVERTISE); }
        if (Build.VERSION.SDK_INT >= 33) { r.add(Manifest.permission.NEARBY_WIFI_DEVICES); r.add(Manifest.permission.POST_NOTIFICATIONS); }
        else { r.add(Manifest.permission.ACCESS_FINE_LOCATION); r.add(Manifest.permission.ACCESS_COARSE_LOCATION); }
        r.removeIf(x -> checkSelfPermission(x) == PackageManager.PERMISSION_GRANTED);
        return r.toArray(new String[0]);
    }

    /** Android 10 to 12: only with the location "always" may an app join the computer's network in the background. */
    private boolean always() {
        return Build.VERSION.SDK_INT < 29 || Build.VERSION.SDK_INT > 32 || checkSelfPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private List<String> missing() {
        List<String> m = new ArrayList<>();
        if (Build.VERSION.SDK_INT < 29 && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) m.add("storage");
        long silent = Store.unanswered(this);
        String[] r = rights();
        if (!Store.radio(this) || silent >= 0 && silent < PATIENCE) r = null;       // an ordinary network needs none of these
        if (r == null) { /* nothing to ask for */ }
        else if (r.length > (Arrays.asList(r).contains(Manifest.permission.POST_NOTIFICATIONS) ? 1 : 0)) m.add("rights");
        else {
            if ("bluetooth".equals(HelpService.problem)) m.add("bluetooth");
            if (!always()) m.add("always");
        }
        if (!getSystemService(PowerManager.class).isIgnoringBatteryOptimizations(getPackageName())) m.add("background");
        if (m.contains("always")) m.remove("background");       // one after the other, under the same name
        return m;
    }

    private void fix(String what) {
        try {
            if (what.equals("rights")) requestPermissions(rights(), 1);
            else if (what.equals("storage")) requestPermissions(new String[]{Manifest.permission.WRITE_EXTERNAL_STORAGE}, 5);
            else if (what.equals("always")) requestPermissions(new String[]{Manifest.permission.ACCESS_BACKGROUND_LOCATION}, 3);
            else if (what.equals("bluetooth") && Pair.bluetoothOn(this)) main.postDelayed(this::draw, 1500);
            else if (what.equals("bluetooth")) startActivityForResult(new Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE), 2);
            else startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + getPackageName())));
        } catch (RuntimeException e) {
            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName())));
        }
    }

    @Override public void onRequestPermissionsResult(int n, String[] names, int[] results) {
        for (int i = 0; i < names.length; i++)          // refused for good: only the system settings can change it
            if (results[i] != PackageManager.PERMISSION_GRANTED && !shouldShowRequestPermissionRationale(names[i]) && !names[i].equals(Manifest.permission.POST_NOTIFICATIONS)) {
                startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName())));
                break;
            }
        HelpService.restart(this);
    }

    private void pair() {
        String c = Keys.clean(code.getText().toString());
        if (c == null) { Toast.makeText(this, R.string.bad_code, Toast.LENGTH_SHORT).show(); return; }
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(code.getWindowToken(), 0);
        code.setText("");
        adding = typed = Meeting.open = false;
        Store.pair(this, c, true);
        HelpService.restart(this);
        main.postDelayed(() -> { HelpService h = HelpService.self; if (h != null) h.post.tell(Store.keys(this).get(0), Post.PAIRED); }, 1200);
        draw();
    }
}
