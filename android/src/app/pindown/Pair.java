package app.pindown;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.content.*;
import android.os.Build;

/** The computer hands over the pairing code through the USB cable, or says that this phone begins to download. */
public class Pair extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent i) {
        String title = i.getStringExtra("begin");
        if (title != null) { HelpService.started(c, title, ""); setResultData("shown"); return; }
        String given = i.getStringExtra("code"), code = given == null ? null : Keys.clean(given);
        if (code != null) {
            boolean radio = i.getBooleanExtra("radio", true);       // programs before 1.4 don't say
            Store.pair(c, code, radio);
            if (radio) bluetoothOn(c);
            HelpService.restart(c);
            setResultData("paired id:" + Store.id(c));
        } else setResultData("id:" + Store.id(c));          // the computer asks which phone this is
    }

    /** Newer Android versions only let the user do this. Returns false then. */
    static boolean bluetoothOn(Context c) {
        BluetoothManager m = c.getSystemService(BluetoothManager.class);
        BluetoothAdapter a = m == null ? null : m.getAdapter();
        try {
            return a != null && (a.isEnabled() || Build.VERSION.SDK_INT < 33 && a.enable());
        } catch (SecurityException e) {
            return false;
        }
    }
}
