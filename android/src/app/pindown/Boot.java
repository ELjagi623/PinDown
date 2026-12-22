package app.pindown;

import android.content.*;

/** Starts waiting for the computer again after the phone was restarted or the app updated. */
public class Boot extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent i) {
        if (Intent.ACTION_MY_PACKAGE_REPLACED.equals(i.getAction())) Update.done(c);
        HelpService.start(c);
    }
}
