// Reaching the phone without a cable and without the router, for networks that keep devices apart:
//  * a Bluetooth signal that wakes the PinDown app on the phone, and listening for the phone's own signal,
//  * a short talk over Bluetooth, for links shared on the phone,
//  * a private network between the two. The computer stays on its own Wi-Fi meanwhile.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Net.NetworkInformation;
using System.Threading.Tasks;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.Advertisement;
using Windows.Devices.Bluetooth.GenericAttributeProfile;
using Windows.Devices.Enumeration;
using Windows.Devices.WiFiDirect;
using Windows.Foundation;
using Windows.Networking.NetworkOperators;
using Windows.Security.Credentials;
using Windows.Storage.Streams;

namespace PinDown
{
    public static class Air
    {
        static readonly object gate = new object();
        public static string LastError = "";

        internal static IBuffer Pack(byte[] data) { var w = new DataWriter(); w.WriteBytes(data); return w.DetachBuffer(); }
        internal static byte[] Unpack(IBuffer b) { var d = new byte[b.Length]; DataReader.FromBuffer(b).ReadBytes(d); return d; }

        internal static Task<T> Wait<T>(IAsyncOperation<T> work)
        {
            var t = new TaskCompletionSource<T>();
            work.Completed = (w, status) =>
            {
                if (status == AsyncStatus.Completed) t.TrySetResult(w.GetResults());
                else t.TrySetException(w.ErrorCode ?? new Exception(status.ToString()));
            };
            return t.Task;
        }

        /// The result, or an exception after some seconds.
        internal static T Get<T>(IAsyncOperation<T> work, int seconds)
        {
            var t = Wait(work);
            if (!t.Wait(seconds * 1000)) { work.Cancel(); throw new TimeoutException(); }
            return t.Result;
        }

        /// "own address, address of everybody" for the real networks this computer is in. VPNs would be a detour.
        public static string[] Addresses()
        {
            var found = new List<string>();
            foreach (var i in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (i.OperationalStatus != OperationalStatus.Up) continue;
                bool wifi = i.NetworkInterfaceType == NetworkInterfaceType.Wireless80211;
                if (!wifi && (i.NetworkInterfaceType != NetworkInterfaceType.Ethernet && i.NetworkInterfaceType != NetworkInterfaceType.GigabitEthernet
                    || unreal.Any(x => i.Description.IndexOf(x, StringComparison.OrdinalIgnoreCase) >= 0))) continue;
                foreach (var a in i.GetIPProperties().UnicastAddresses)
                {
                    var b = a.Address.GetAddressBytes();
                    if (b.Length != 4 || b[0] == 127 || b[0] == 169 && b[1] == 254) continue;
                    var m = a.IPv4Mask.GetAddressBytes();
                    found.Add(a.Address + " " + string.Join(".", b.Select((x, n) => (x | ~m[n] & 255).ToString())));
                }
            }
            return found.ToArray();
        }
        static readonly string[] unreal = { "virtual", "hyper-v", "vmware", "zerotier", "tailscale", "wireguard", "wintun", "tap", "tunnel", "vpn", "loopback" };

        // ---- calling: small Bluetooth signals, repeated until StopSignals

        static readonly List<BluetoothLEAdvertisementPublisher> signals = new List<BluetoothLEAdvertisementPublisher>();

        /// False: this computer has no Bluetooth, or it is off.
        public static bool Signal(byte[] data)
        {
            lock (gate)
                try
                {
                    var p = new BluetoothLEAdvertisementPublisher();
                    p.Advertisement.ManufacturerData.Add(new BluetoothLEManufacturerData(0xFFFF, Pack(data)));
                    p.Start();
                    signals.Add(p);
                    return true;
                }
                catch (Exception e) { LastError = e.Message; return false; }
        }

        public static void StopSignals()
        {
            lock (gate)
            {
                foreach (var p in signals) try { p.Stop(); } catch (Exception) { }
                signals.Clear();
            }
        }

        // ---- listening for phones that have something for us

        static BluetoothLEAdvertisementWatcher watcher;
        static readonly Dictionary<string, string> heard = new Dictionary<string, string>();

        /// Passive: the computer sends nothing, and only PinDown's signals are reported.
        public static bool Listen()
        {
            lock (gate)
            {
                if (watcher != null && watcher.Status == BluetoothLEAdvertisementWatcherStatus.Started) return true;
                try
                {
                    var w = new BluetoothLEAdvertisementWatcher { ScanningMode = BluetoothLEScanningMode.Passive };
                    w.AdvertisementFilter.BytePatterns.Add(new BluetoothLEAdvertisementBytePattern(0xFF, 0, Pack(new byte[] { 0xFF, 0xFF, (byte)'P', (byte)'U' })));
                    w.Received += (s, e) =>
                    {
                        foreach (var m in e.Advertisement.ManufacturerData)
                        {
                            var d = Unpack(m.Data);
                            if (m.CompanyId != 0xFFFF || d.Length != 7) continue;
                            var id = BitConverter.ToString(d, 2, 4).Replace("-", "").ToLowerInvariant();
                            lock (heard) if (heard.Count < 50) heard[id] = d[6] + " " + e.BluetoothAddress + " " + (int)e.BluetoothAddressType;
                        }
                    };
                    w.Start();
                    watcher = w;
                    return true;
                }
                catch (Exception e) { LastError = e.Message; watcher = null; return false; }
            }
        }

        /// "id what address kind" for everything heard since the last time.
        public static string[] Heard()
        {
            lock (heard)
            {
                var all = heard.Select(h => h.Key + " " + h.Value).ToArray();
                heard.Clear();
                return all;
            }
        }

        public static void StopListening()
        {
            lock (gate)
            {
                if (watcher != null) try { watcher.Stop(); } catch (Exception) { }
                watcher = null;
            }
        }

        // ---- the private network with a name and a password. Whoever knows both gets in; nobody has to be asked.

        static NetworkOperatorTetheringManager spot;
        public static string SpotState = "off";             // off, starting, on, or what went wrong

        /// `band`: 0 whatever Windows likes, 1 = 2.4 GHz, 2 = 5 GHz.
        /// Only for this session: a hotspot the user has set up in Windows keeps its settings, and one that is on is left alone.
        public static void OpenSpot(string name, string password, int band)
        {
            lock (gate)
            {
                if (SpotState == "starting" || SpotState == "on") return;
                try
                {
                    var internet = Windows.Networking.Connectivity.NetworkInformation.GetInternetConnectionProfile();
                    if (internet == null) { SpotState = "offline"; return; }
                    var m = NetworkOperatorTetheringManager.CreateFromConnectionProfile(internet);
                    if (m.TetheringOperationalState != TetheringOperationalState.Off) { SpotState = "in use"; return; }
                    var c = new NetworkOperatorTetheringSessionAccessPointConfiguration { Ssid = name, Passphrase = password };
                    c.Band = (TetheringWiFiBand)(band & 3);
                    if ((band & 4) != 0) c.PerformancePriority = TetheringWiFiPerformancePriority.TetheringOverStation;
                    SpotState = "starting";
                    spot = m;
                    Wait(m.StartTetheringAsync(c)).ContinueWith(r =>
                    {
                        bool good = !r.IsFaulted && r.Result.Status == TetheringOperationStatus.Success;
                        if (!good) LastError = r.IsFaulted ? r.Exception.InnerException.Message : r.Result.Status + " " + r.Result.AdditionalErrorMessage;
                        lock (gate)
                        {
                            if (spot == m) SpotState = good ? "on" : "failed";
                            else if (good) Wait(m.StopTetheringAsync());       // closed meanwhile
                        }
                    });
                }
                catch (Exception e) { SpotState = "failed"; LastError = e.Message; spot = null; }     // before Windows 11 24H2
            }
        }

        public static void CloseSpot()
        {
            NetworkOperatorTetheringManager m;
            bool on;
            lock (gate) { m = spot; on = SpotState == "on"; spot = null; SpotState = "off"; }
            if (m != null && on) try { Get(m.StopTetheringAsync(), 8); } catch (Exception e) { LastError = e.Message; }
        }

        /// The program ended last time without closing its hotspot.
        public static void CloseLeftover()
        {
            try
            {
                var m = NetworkOperatorTetheringManager.CreateFromConnectionProfile(Windows.Networking.Connectivity.NetworkInformation.GetInternetConnectionProfile());
                if (m.TetheringOperationalState == TetheringOperationalState.On) Get(m.StopTetheringAsync(), 8);
            }
            catch (Exception e) { LastError = e.Message; }
        }

        // ---- Wi-Fi Direct, for computers and phones that cannot do the above

        static WiFiDirectAdvertisementPublisher net;
        static WiFiDirectConnectionListener listener;
        static readonly Dictionary<string, WiFiDirectDevice> joined = new Dictionary<string, WiFiDirectDevice>();
        static readonly HashSet<string> strangers = new HashSet<string>();
        public static string NetState = "off";

        public static void OpenNet(string name, string password)
        {
            lock (gate)
            {
                if (net != null) return;
                try
                {
                    listener = new WiFiDirectConnectionListener();
                    listener.ConnectionRequested += (s, e) => { var r = e.GetConnectionRequest(); Task.Run(() => Accept(r)); };
                    net = new WiFiDirectAdvertisementPublisher();
                    var a = net.Advertisement;
                    a.IsAutonomousGroupOwnerEnabled = true;
                    a.ListenStateDiscoverability = WiFiDirectAdvertisementListenStateDiscoverability.Normal;
                    a.LegacySettings.IsEnabled = true;
                    a.LegacySettings.Ssid = name;
                    a.LegacySettings.Passphrase = new PasswordCredential { Password = password };
                    net.StatusChanged += (s, e) => { if (s == net) NetState = e.Error == WiFiDirectError.Success ? e.Status.ToString() : e.Error.ToString(); };
                    net.Start();
                }
                catch (Exception e) { NetState = "failed"; LastError = e.Message; net = null; listener = null; }
            }
        }

        static async Task Accept(WiFiDirectConnectionRequest request)
        {
            try
            {
                using (request)
                {
                    var id = request.DeviceInformation.Id;
                    lock (gate) if (net == null || strangers.Contains(Name(id))) return;
                    var pairing = request.DeviceInformation.Pairing;
                    if (!pairing.IsPaired)
                    {
                        pairing.Custom.PairingRequested += (p, q) => q.Accept();
                        var how = new WiFiDirectConnectionParameters { PreferredPairingProcedure = WiFiDirectPairingProcedure.Invitation, GroupOwnerIntent = 15 };
                        await Wait(pairing.Custom.PairAsync(DevicePairingKinds.ConfirmOnly, DevicePairingProtectionLevel.Default, how));
                    }
                    var device = await Wait(WiFiDirectDevice.FromIdAsync(id));
                    if (device == null) return;
                    device.ConnectionStatusChanged += (d, e) => { if (d.ConnectionStatus == WiFiDirectConnectionStatus.Disconnected) lock (gate) joined.Remove(id); };
                    lock (gate) joined[id] = device;
                }
            }
            catch (Exception e) { LastError = e.Message; }
        }

        static string Name(string id) { return id.Split('_')[0]; }

        /// Addresses of the devices that have joined. Who they are has to be asked, see wireless.py.
        public static string[] Joined()
        {
            lock (gate)
            {
                var found = new List<string>();
                foreach (var d in joined.Values)
                    try { found.AddRange(d.GetConnectionEndpointPairs().Select(p => p.RemoteHostName.CanonicalName)); }
                    catch (Exception e) { LastError = e.Message; }
                return found.Distinct().ToArray();
            }
        }

        /// It could not prove that it is one of our phones: out, and not again.
        public static void Drop(string address)
        {
            lock (gate)
                foreach (var j in joined.ToArray())
                    try
                    {
                        if (j.Value.GetConnectionEndpointPairs().All(p => p.RemoteHostName.CanonicalName != address)) continue;
                        strangers.Add(Name(j.Key));
                        joined.Remove(j.Key);
                        j.Value.Dispose();
                    }
                    catch (Exception e) { LastError = e.Message; }
        }

        public static void CloseNet()
        {
            lock (gate)
            {
                foreach (var d in joined.Values) try { d.Dispose(); } catch (Exception) { }
                joined.Clear();
                strangers.Clear();
                if (net != null) try { net.Stop(); } catch (Exception) { }
                net = null; listener = null;
                NetState = "off";
            }
        }
    }

    /// A talk with the phone over Bluetooth. Every call waits, so use it from a thread of its own.
    public sealed class Wire : IDisposable
    {
        static readonly Guid service = new Guid("9d1f0b60-5044-4e6c-8b1e-50444c494e4b"), toPhone = new Guid("9d1f0b61-5044-4e6c-8b1e-50444c494e4b"),
            toComputer = new Guid("9d1f0b62-5044-4e6c-8b1e-50444c494e4b");
        BluetoothLEDevice device;
        GattSession session;
        GattDeviceService talk;
        GattCharacteristic write, read;

        public Wire(ulong address, int kind)
        {
            try
            {
                device = Air.Get(BluetoothLEDevice.FromBluetoothAddressAsync(address, (BluetoothAddressType)kind), 8);
                if (device == null) throw new Exception("gone");
                session = Air.Get(GattSession.FromDeviceIdAsync(device.BluetoothDeviceId), 8);
                var s = Air.Get(device.GetGattServicesForUuidAsync(service, BluetoothCacheMode.Uncached), 12);
                if (s.Status != GattCommunicationStatus.Success || s.Services.Count == 0) throw new Exception("no answer");
                talk = s.Services[0];
                var c = Air.Get(talk.GetCharacteristicsAsync(BluetoothCacheMode.Uncached), 8);
                write = c.Characteristics.First(x => x.Uuid == toPhone);
                read = c.Characteristics.First(x => x.Uuid == toComputer);
            }
            catch (Exception) { Dispose(); throw; }
        }

        public void Write(byte[] data)
        {
            int most = Math.Max(20, session.MaxPduSize - 3);
            for (int i = 0; i < data.Length; i += most)
                if (Air.Get(write.WriteValueAsync(Air.Pack(data.Skip(i).Take(most).ToArray()), GattWriteOption.WriteWithResponse), 8) != GattCommunicationStatus.Success)
                    throw new Exception("not sent");
        }

        /// The next bytes; none when the phone has hung up.
        public byte[] Read()
        {
            var r = Air.Get(read.ReadValueAsync(BluetoothCacheMode.Uncached), 12);
            if (r.Status != GattCommunicationStatus.Success) throw new Exception("not received");
            return Air.Unpack(r.Value);
        }

        public void Dispose()
        {
            foreach (var x in new IDisposable[] { talk, session, device }) if (x != null) try { x.Dispose(); } catch (Exception) { }
            talk = null; session = null; device = null;
        }
    }
}
