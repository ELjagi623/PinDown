package app.pindown;

import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanResult;
import android.content.*;
import java.util.Arrays;
import java.util.List;

/** The phone's Bluetooth heard the computer calling. */
public class Bell extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent i) {
        List<ScanResult> all = i.getParcelableArrayListExtra(BluetoothLeScanner.EXTRA_LIST_SCAN_RESULT);
        if (all == null) return;
        for (ScanResult r : all) {
            byte[] d = r.getScanRecord() == null ? null : r.getScanRecord().getManufacturerSpecificData(0xFFFF);
            if (d == null || d.length < 7) continue;
            for (Keys k : Store.keys(c)) {
                if (!Arrays.equals(k.id, Arrays.copyOfRange(d, 2, 6))) continue;
                HelpService s = HelpService.self;
                if (s == null) HelpService.start(c); else s.called(k, d[6], d.length < 21 ? null : Arrays.copyOfRange(d, 7, 21));
            }
        }
    }
}
