// ArcherWindow: the companion app's own window.
//
// A WinForms form hosting the page in WebView2, the Edge engine Windows ships. The window belongs to
// this process, so it has its own taskbar button, icon and Alt-Tab entry (AppUserModelID
// Archer.Companion), apart from any browser, and pinning it pins Archer: the button relaunches
// through archerw.exe (--relaunch).
//
// The frame is Windows' own with the caption taken away, the way Windows Terminal does it: the left,
// right and bottom resize borders stay native (invisible, outside the visible edge), and the page is
// the title bar. Its header carries `app-region: drag`, which WebView2 turns into a real caption
// (move, Snap, double-click to maximise, the system menu on right-click); it draws minimise,
// maximise and close itself and posts them here, and posts "resize:top..." for the top edge, which
// has no border to grab.
//
// One window per Archer address: a later launch hands its page to the open window over a named pipe
// ("open <url>"), and the launcher's Quit sends "close". Size, place and maximised state are kept in
// the JSON file named by --state. When Archer's server can't be reached, the window shows the splash
// mark and goes back to the page as soon as /health answers.
//
// Without the WebView2 runtime (or with --browser-window) it opens a Chromium --app window, and
// without a Chromium browser, the default browser.
//
// Builds with the .NET Framework compiler that ships with Windows (window\build.ps1), so C# 5.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("Archer")]
[assembly: AssemblyProduct("Archer")]
[assembly: AssemblyDescription("Archer")]
[assembly: AssemblyVersion("1.0.0.0")]

namespace ArcherWindow
{
    static class Program
    {
        public const string AppId = "Archer.Companion";
        public static string Version = "1.0";
        public static string Url, StatePath, WebViewData, LogPath, Relaunch, Splash;
        public static bool ForceBrowser, DebugMode;

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)] static extern int SetCurrentProcessExplicitAppUserModelID(string id);
        [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int processId);

        [STAThread]
        static int Main(string[] args)
        {
            WebView2Files.Hook();
            Dpi.Aware();
            try { Version = Resources.Text("version.txt").Trim(); } catch { }

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--state" && i + 1 < args.Length) StatePath = args[++i];
                else if (a == "--webview-data" && i + 1 < args.Length) WebViewData = args[++i];
                else if (a == "--relaunch" && i + 1 < args.Length) Relaunch = args[++i];
                else if (a == "--splash" && i + 1 < args.Length) Splash = args[++i];
                else if (a == "--log" && i + 1 < args.Length) LogPath = args[++i];
                else if (a == "--browser-window") ForceBrowser = true;
                else if (a == "--debug") DebugMode = true;
                else if (!a.StartsWith("--") && Url == null) Url = a;
            }
            // Started on its own (an old pin, a double-click): Archer's launcher knows what to open.
            if (Url == null) return StartLauncher();
            if (Splash == null && Url.StartsWith("file:", StringComparison.OrdinalIgnoreCase))
            {
                int hash = Url.IndexOf('#');
                Splash = hash < 0 ? Url : Url.Substring(0, hash);
            }

            Application.ThreadException += (s, e) => Note("thread exception: " + e.Exception);
            AppDomain.CurrentDomain.UnhandledException += (s, e) => Note("unhandled: " + e.ExceptionObject);
            Note("start pid=" + Process.GetCurrentProcess().Id + " " + Url);
            // The taskbar group, icon and pin target, told to Windows before any window exists.
            try { SetCurrentProcessExplicitAppUserModelID(AppId); } catch { }

            if (ForceBrowser || !WebView2Files.Available()) return BrowserFallback();

            bool mine;
            var mutex = new Mutex(true, "Local\\Archer.Companion.Window." + Port(), out mine);
            if (!mine)
            {
                // Archer is already open: let it come to the front, and send it this page.
                try { AllowSetForegroundWindow(-1); } catch { }
                if (Link.Send(Port(), "open " + Url)) return 0;
                // Its window is closing: wait for it to go, then take over.
                try { mine = mutex.WaitOne(4000); }
                catch (AbandonedMutexException) { mine = true; }
                if (!mine) return 2;
            }
            try
            {
                bool shown = Show();
                return shown ? 0 : BrowserFallback();
            }
            finally
            {
                try { mutex.ReleaseMutex(); } catch { }
                GC.KeepAlive(mutex);
            }
        }

        // Separate from Main so the WebView2 assemblies load only after Hook has run.
        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
        static bool Show()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            var window = new CompanionWindow(Url);
            var context = new ApplicationContext();
            window.FormClosed += (s, e) => context.ExitThread();
            var link = new Thread(() => Link.Serve(Port(), line =>
            {
                try { window.BeginInvoke((Action)(() => window.Command(line))); } catch { }
            }));
            link.IsBackground = true;
            link.Start();
            window.Start();
            Application.Run(context);
            return !window.Failed;
        }

        // The Archer page a URL stands for: the splash (a file:// page) names it after its '#'.
        public static string Target(string page)
        {
            int hash = page.IndexOf('#');
            if (hash >= 0 && page.StartsWith("file:", StringComparison.OrdinalIgnoreCase))
            {
                try { return Uri.UnescapeDataString(page.Substring(hash + 1)); } catch { }
            }
            return page;
        }

        // One window per Archer port, so a development copy and the installed one never share a window.
        public static int Port()
        {
            Uri uri;
            return Uri.TryCreate(Target(Url), UriKind.Absolute, out uri) && uri.Scheme.StartsWith("http") ? uri.Port : 0;
        }

        // ArcherWindow.exe lives in <Archer>\bin (installed) or <Archer>\window\dist (built here).
        static string Launcher()
        {
            var dir = new DirectoryInfo(Path.GetDirectoryName(Application.ExecutablePath));
            for (int up = 0; up < 3 && dir != null; up++, dir = dir.Parent)
            {
                string exe = Path.Combine(dir.FullName, ".venv", "Scripts", "archerw.exe");
                if (File.Exists(exe)) return exe;
            }
            return null;
        }

        static int StartLauncher()
        {
            string exe = Launcher();
            if (exe != null)
            {
                try
                {
                    Process.Start(new ProcessStartInfo(exe) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(Path.GetDirectoryName(Path.GetDirectoryName(exe))) });
                    return 0;
                }
                catch { }
            }
            MessageBox.Show("Open Archer from the Start menu.", "Archer", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 2;
        }

        // No WebView2 (or --browser-window): a Chromium --app window with its own profile, then the
        // default browser.
        static int BrowserFallback()
        {
            Note("browser fallback");
            var place = Placement.Load(StatePath);
            var bounds = place.Bounds();
            double scale = Dpi.OfPoint(new Point(bounds.Left + bounds.Width / 2, bounds.Top + bounds.Height / 2));
            // Chromium takes its window size and place in device-independent pixels.
            int w = (int)Math.Round(bounds.Width / scale), h = (int)Math.Round(bounds.Height / scale);
            int x = (int)Math.Round(bounds.Left / scale), y = (int)Math.Round(bounds.Top / scale);
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string pf = Environment.GetEnvironmentVariable("ProgramFiles") ?? "";
            string pf86 = Environment.GetEnvironmentVariable("ProgramFiles(x86)") ?? "";
            var candidates = new[]
            {
                Path.Combine(pf86, @"Microsoft\Edge\Application\msedge.exe"),
                Path.Combine(pf, @"Microsoft\Edge\Application\msedge.exe"),
                Path.Combine(pf, @"Google\Chrome\Application\chrome.exe"),
                Path.Combine(local, @"Google\Chrome\Application\chrome.exe"),
                Path.Combine(local, @"imput\Helium\Application\chrome.exe"),
                Path.Combine(pf, @"BraveSoftware\Brave-Browser\Application\brave.exe"),
            };
            string profile = Path.Combine(Path.GetTempPath(), "Archer-companion");
            foreach (string exe in candidates)
            {
                if (!File.Exists(exe)) continue;
                try
                {
                    Process.Start(new ProcessStartInfo(exe, string.Format(CultureInfo.InvariantCulture,
                        "--app=\"{0}\" --user-data-dir=\"{1}\" --window-size={2},{3} --window-position={4},{5} " +
                        "--no-first-run --no-default-browser-check --disable-background-mode --disable-sync " +
                        "--disable-features=Translate,msEdgeFirstRunExperience,msImplicitSignin --force-dark-mode",
                        Url, profile, w, h, x, y)) { UseShellExecute = false });
                    return 0;
                }
                catch { }
            }
            try { Process.Start(Target(Url)); } catch { return 1; }
            return 0;
        }

        // Troubleshooting only (--log <file>): a line per step, since a winexe has no console.
        public static void Note(string text)
        {
            if (string.IsNullOrEmpty(LogPath)) return;
            try { File.AppendAllText(LogPath, DateTime.Now.ToString("HH:mm:ss.fff", CultureInfo.InvariantCulture) + "  " + text + Environment.NewLine); }
            catch { }
        }
    }

    // The embedded WebView2 assemblies and loader. Holds no WebView2 types, so Main can run it before
    // anything that needs them is compiled.
    static class WebView2Files
    {
        public static void Hook()
        {
            AppDomain.CurrentDomain.AssemblyResolve += (s, e) =>
            {
                string name = new AssemblyName(e.Name).Name;
                if (!name.StartsWith("Microsoft.Web.WebView2.")) return null;
                var bytes = Resources.Bytes("lib/" + name + ".dll");
                return bytes == null ? null : Assembly.Load(bytes);
            };
        }

        // WebView2Loader.dll for this process's architecture, written once per version into %TEMP%.
        static string LoaderDir()
        {
            string arch = !Environment.Is64BitProcess ? "x86"
                : (Environment.GetEnvironmentVariable("PROCESSOR_ARCHITECTURE") ?? "").Equals("ARM64", StringComparison.OrdinalIgnoreCase) ? "arm64" : "x64";
            var bytes = Resources.Bytes("native/" + arch + "/WebView2Loader.dll");
            if (bytes == null) return null;
            string dir = Path.Combine(Path.GetTempPath(), "ArcherWindow", Program.Version, arch);
            string file = Path.Combine(dir, "WebView2Loader.dll");
            if (!File.Exists(file) || new FileInfo(file).Length != bytes.Length)
            {
                Directory.CreateDirectory(dir);
                File.WriteAllBytes(file, bytes);
            }
            return dir;
        }

        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
        public static bool Available()
        {
            try
            {
                string loader = LoaderDir();
                if (loader == null) return false;
                CoreWebView2Environment.SetLoaderDllFolderPath(loader);
                string version = CoreWebView2Environment.GetAvailableBrowserVersionString();
                Program.Note("webview2 runtime " + version);
                return !string.IsNullOrEmpty(version) && version != "0.0.0.0";
            }
            catch (Exception error)
            {
                Program.Note("no webview2 runtime: " + error.Message);
                return false;
            }
        }
    }

    static class Resources
    {
        public static byte[] Bytes(string name)
        {
            using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
            {
                if (s == null) return null;
                var ms = new MemoryStream();
                s.CopyTo(ms);
                return ms.ToArray();
            }
        }

        public static string Text(string name)
        {
            var bytes = Bytes(name);
            return bytes == null ? "" : Encoding.UTF8.GetString(bytes);
        }

        public static Stream Open(string name)
        {
            return Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
        }
    }

    static class Dpi
    {
        [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr value);
        [DllImport("shcore.dll")] static extern int SetProcessDpiAwareness(int value);
        [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr hwnd);
        [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(Point p, int flags);
        [DllImport("shcore.dll")] static extern int GetDpiForMonitor(IntPtr monitor, int kind, out uint x, out uint y);
        [DllImport("user32.dll")] public static extern int GetSystemMetricsForDpi(int index, uint dpi);

        // Per-monitor v2, so the window and WebView2 render sharply on every screen.
        public static void Aware()
        {
            try { if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return; } catch { }
            try { SetProcessDpiAwareness(2); } catch { }
        }

        public static uint Of(IntPtr hwnd)
        {
            try { uint dpi = GetDpiForWindow(hwnd); if (dpi >= 96) return dpi; } catch { }
            return 96;
        }

        public static double OfPoint(Point p)
        {
            try
            {
                uint x, y;
                if (GetDpiForMonitor(MonitorFromPoint(p, 2), 0, out x, out y) == 0 && x >= 96) return x / 96.0;
            }
            catch { }
            return 1.0;
        }
    }

    // Where the window was: its normal (restored) rectangle in physical pixels, and whether it was
    // maximised. Physical pixels are what Windows itself keeps in a window placement; a place that is
    // no longer on any screen (a monitor unplugged) comes back centred on the main one.
    class Placement
    {
        const int DefaultWidth = 1120, DefaultHeight = 820;  // DIPs
        public Rectangle Normal;
        public bool Maximized, Known;

        public static Placement Load(string path)
        {
            var p = new Placement();
            try
            {
                if (string.IsNullOrEmpty(path) || !File.Exists(path)) return p;
                string text = File.ReadAllText(path, Encoding.UTF8);
                p.Normal = new Rectangle(Read(text, "x"), Read(text, "y"), Read(text, "width"), Read(text, "height"));
                p.Maximized = Regex.IsMatch(text, "\"maximized\"\\s*:\\s*true");
                p.Known = p.Normal.Width >= 200 && p.Normal.Height >= 150;
            }
            catch { p.Known = false; }
            return p;
        }

        static int Read(string text, string key)
        {
            var m = Regex.Match(text, "\"" + key + "\"\\s*:\\s*(-?[0-9]+)");
            int value;
            return m.Success && int.TryParse(m.Groups[1].Value, NumberStyles.Integer, CultureInfo.InvariantCulture, out value) ? value : 0;
        }

        public void Save(string path)
        {
            if (string.IsNullOrEmpty(path)) return;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                string json = string.Format(CultureInfo.InvariantCulture,
                    "{{\n  \"x\": {0},\n  \"y\": {1},\n  \"width\": {2},\n  \"height\": {3},\n  \"maximized\": {4}\n}}\n",
                    Normal.X, Normal.Y, Normal.Width, Normal.Height, Maximized ? "true" : "false");
                // Written whole, then moved into place, so a crash never leaves half a file.
                string temp = path + ".tmp";
                File.WriteAllText(temp, json, new UTF8Encoding(false));
                if (File.Exists(path)) File.Replace(temp, path, null);
                else File.Move(temp, path);
            }
            catch (Exception error) { Program.Note("couldn't save the window's place: " + error.Message); }
        }

        // The rectangle to open at: the saved one when enough of it is on a screen to grab, else the
        // default size centred on the main screen's work area.
        public Rectangle Bounds()
        {
            if (Known)
            {
                foreach (var screen in Screen.AllScreens)
                {
                    var seen = Rectangle.Intersect(screen.WorkingArea, Normal);
                    if (seen.Width >= 160 && seen.Height >= 48)
                    {
                        var area = screen.WorkingArea;
                        return new Rectangle(Normal.X, Normal.Y, Math.Min(Normal.Width, area.Width), Math.Min(Normal.Height, area.Height));
                    }
                }
            }
            var main = Screen.PrimaryScreen.WorkingArea;
            double s = Dpi.OfPoint(new Point(main.Left + main.Width / 2, main.Top + main.Height / 2));
            int w = Math.Min((int)Math.Round(DefaultWidth * s), main.Width - 32);
            int h = Math.Min((int)Math.Round(DefaultHeight * s), main.Height - 32);
            return new Rectangle(main.Left + (main.Width - w) / 2, main.Top + (main.Height - h) / 2, w, h);
        }
    }

    // The single-instance pipe: a later launch writes one line ("open <url>" or "close") and goes.
    static class Link
    {
        static string Name(int port) { return "ArcherCompanionWindow-" + port.ToString(CultureInfo.InvariantCulture); }

        public static void Serve(int port, Action<string> onLine)
        {
            while (true)
            {
                try
                {
                    using (var server = new NamedPipeServerStream(Name(port), PipeDirection.In, 1))
                    {
                        server.WaitForConnection();
                        string line;
                        using (var reader = new StreamReader(server, new UTF8Encoding(false)))
                            line = reader.ReadLine();
                        if (!string.IsNullOrEmpty(line)) onLine(line);
                    }
                }
                catch { Thread.Sleep(150); }
            }
        }

        public static bool Send(int port, string line)
        {
            // The open window may still be starting its listener, or busy with another launch.
            for (int attempt = 0; attempt < 16; attempt++)
            {
                try
                {
                    using (var client = new NamedPipeClientStream(".", Name(port), PipeDirection.Out))
                    {
                        client.Connect(250);
                        var bytes = new UTF8Encoding(false).GetBytes(line + "\n");
                        client.Write(bytes, 0, bytes.Length);
                        client.Flush();
                        return true;
                    }
                }
                catch { Thread.Sleep(120); }
            }
            return false;
        }
    }

    // The window's taskbar identity: its AppUserModelID, and the command, name and icon a pinned
    // button uses. Without a relaunch command Windows would pin ArcherWindow.exe with no page to open.
    static class Taskbar
    {
        [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IPropertyStore
        {
            [PreserveSig] int GetCount(out uint count);
            [PreserveSig] int GetAt(uint index, out PropertyKey key);
            [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
            [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant value);
            [PreserveSig] int Commit();
        }

        [StructLayout(LayoutKind.Sequential, Pack = 4)]
        struct PropertyKey
        {
            public Guid Format;
            public uint Id;
            public PropertyKey(uint id) { Format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"); Id = id; }
        }

        [StructLayout(LayoutKind.Explicit, Size = 16)]
        struct PropVariant
        {
            [FieldOffset(0)] public ushort Type;
            [FieldOffset(8)] public IntPtr Pointer;
        }

        [DllImport("shell32.dll")] static extern int SHGetPropertyStoreForWindow(IntPtr hwnd, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out IPropertyStore store);
        [DllImport("ole32.dll")] static extern int PropVariantClear(ref PropVariant value);

        const uint RelaunchCommand = 2, RelaunchIcon = 3, RelaunchName = 4, AppUserModelId = 5;

        public static void Claim(IntPtr hwnd, string relaunch, string icon)
        {
            var values = new List<KeyValuePair<uint, string>>();
            if (!string.IsNullOrEmpty(relaunch))
            {
                values.Add(new KeyValuePair<uint, string>(RelaunchCommand, relaunch));
                values.Add(new KeyValuePair<uint, string>(RelaunchName, "Archer"));
                values.Add(new KeyValuePair<uint, string>(RelaunchIcon, icon));
            }
            values.Add(new KeyValuePair<uint, string>(AppUserModelId, Program.AppId));  // last, after its relaunch details
            Set(hwnd, values);
        }

        // Windows asks for these to be cleared before the window goes.
        public static void Release(IntPtr hwnd)
        {
            Set(hwnd, new List<KeyValuePair<uint, string>>
            {
                new KeyValuePair<uint, string>(AppUserModelId, null),
                new KeyValuePair<uint, string>(RelaunchCommand, null),
                new KeyValuePair<uint, string>(RelaunchName, null),
                new KeyValuePair<uint, string>(RelaunchIcon, null),
            });
        }

        static void Set(IntPtr hwnd, List<KeyValuePair<uint, string>> values)
        {
            try
            {
                var iid = typeof(IPropertyStore).GUID;
                IPropertyStore store;
                if (SHGetPropertyStoreForWindow(hwnd, ref iid, out store) != 0 || store == null) return;
                try
                {
                    foreach (var pair in values)
                    {
                        var key = new PropertyKey(pair.Key);
                        var value = new PropVariant();
                        if (pair.Value != null)
                        {
                            value.Type = 31;  // VT_LPWSTR
                            value.Pointer = Marshal.StringToCoTaskMemUni(pair.Value);
                        }
                        store.SetValue(ref key, ref value);
                        PropVariantClear(ref value);
                    }
                    store.Commit();
                }
                finally { Marshal.ReleaseComObject(store); }
            }
            catch (Exception error) { Program.Note("taskbar properties: " + error.Message); }
        }
    }

    class CompanionWindow : Form
    {
        const int WM_NCCALCSIZE = 0x0083, WM_NCHITTEST = 0x0084, WM_NCLBUTTONDOWN = 0x00A1,
                  WM_GETMINMAXINFO = 0x0024, WM_DPICHANGED = 0x02E0, WM_EXITSIZEMOVE = 0x0232,
                  WM_SYSCOMMAND = 0x0112, SC_KEYMENU = 0xF100;
        const int HTCLIENT = 1, HTCAPTION = 2, HTLEFT = 10, HTRIGHT = 11, HTTOP = 12, HTTOPLEFT = 13,
                  HTTOPRIGHT = 14, HTBOTTOM = 15, HTBOTTOMLEFT = 16, HTBOTTOMRIGHT = 17;
        const int SM_CYSIZEFRAME = 33, SM_CXPADDEDBORDER = 92;
        const int MinWidth = 720, MinHeight = 520;  // DIPs; the companion's narrowest layout

        [StructLayout(LayoutKind.Sequential)] struct Rect { public int Left, Top, Right, Bottom; }
        [StructLayout(LayoutKind.Sequential)] struct MinMaxInfo { public Point Reserved, MaxSize, MaxPosition, MinTrackSize, MaxTrackSize; }
        [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
        [DllImport("user32.dll")] static extern bool ReleaseCapture();
        [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hwnd, int msg, IntPtr w, IntPtr l);
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool IsZoomed(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr hwnd, int cmd);
        [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int w, int h, uint flags);

        static readonly Color Ground = Color.FromArgb(10, 10, 10);  // archer.css --bg

        readonly WebView2 view = new WebView2();
        readonly Placement placement;
        readonly Uri home;                 // Archer's address: only its pages load in here
        string page;                       // the Archer page to show (and to come back to)
        bool revealed, waiting, active;
        System.Windows.Forms.Timer reconnect;

        public bool Failed;

        public CompanionWindow(string url)
        {
            page = Program.Target(url);
            Uri.TryCreate(page, UriKind.Absolute, out home);
            placement = Placement.Load(Program.StatePath);

            Text = "Archer";
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.Sizable;
            StartPosition = FormStartPosition.Manual;
            BackColor = Ground;
            Bounds = placement.Bounds();
            if (placement.Known && placement.Maximized) WindowState = FormWindowState.Maximized;
            try
            {
                using (var stream = Resources.Open("archer.ico"))
                    if (stream != null) Icon = new Icon(stream);
            }
            catch { }
            view.Dock = DockStyle.Fill;
            view.DefaultBackgroundColor = Ground;
            Controls.Add(view);
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            int on = 1, round = 2, border = 0x00262626;           // COLORREF: 0x00BBGGRR
            DwmSetWindowAttribute(Handle, 20, ref on, 4);         // dark system menu and frame
            DwmSetWindowAttribute(Handle, 33, ref round, 4);      // Windows 11 rounded corners
            DwmSetWindowAttribute(Handle, 34, ref border, 4);     // a hairline that matches the page
            string exe = Application.ExecutablePath;
            Taskbar.Claim(Handle, Program.Relaunch, exe + ",0");
            // The frame was measured with a caption; ask for it again now that WM_NCCALCSIZE drops it.
            SetWindowPos(Handle, IntPtr.Zero, 0, 0, 0, 0, 0x0027);  // NOMOVE | NOSIZE | NOZORDER | FRAMECHANGED
        }

        protected override void OnHandleDestroyed(EventArgs e)
        {
            Taskbar.Release(Handle);
            base.OnHandleDestroyed(e);
        }

        protected override void WndProc(ref Message m)
        {
            switch (m.Msg)
            {
                case WM_NCCALCSIZE:
                    if (m.WParam == IntPtr.Zero) break;
                    // Windows sizes the frame, then the top is given back to the page: no caption,
                    // while the side and bottom borders stay Windows' own (invisible) resize handles.
                    // Maximised, a window overhangs the screen by its frame, which the top would show.
                    var before = (Rect)Marshal.PtrToStructure(m.LParam, typeof(Rect));
                    base.WndProc(ref m);
                    var after = (Rect)Marshal.PtrToStructure(m.LParam, typeof(Rect));
                    after.Top = before.Top + (IsZoomed(Handle) ? FrameThickness() : 0);
                    Marshal.StructureToPtr(after, m.LParam, false);
                    m.Result = IntPtr.Zero;
                    return;
                case WM_NCHITTEST:
                    base.WndProc(ref m);
                    // The strip along the top, where the caption's resize border used to be.
                    if (m.Result.ToInt32() == HTCLIENT && WindowState == FormWindowState.Normal)
                    {
                        int lp = m.LParam.ToInt32();
                        var p = PointToClient(new Point((short)(lp & 0xFFFF), (short)((lp >> 16) & 0xFFFF)));
                        if (p.Y < FrameThickness()) m.Result = new IntPtr(p.X < 16 ? HTTOPLEFT : p.X >= ClientSize.Width - 16 ? HTTOPRIGHT : HTTOP);
                    }
                    return;
                case WM_GETMINMAXINFO:
                    base.WndProc(ref m);
                    var info = (MinMaxInfo)Marshal.PtrToStructure(m.LParam, typeof(MinMaxInfo));
                    double s = IsHandleCreated ? Dpi.Of(Handle) / 96.0 : 1;
                    info.MinTrackSize = new Point((int)Math.Round(MinWidth * s), (int)Math.Round(MinHeight * s));
                    Marshal.StructureToPtr(info, m.LParam, false);
                    m.Result = IntPtr.Zero;
                    return;
                case WM_DPICHANGED:
                    // Moved to a screen with another scale: take the size Windows suggests for it.
                    var r = (Rect)Marshal.PtrToStructure(m.LParam, typeof(Rect));
                    SetWindowPos(Handle, IntPtr.Zero, r.Left, r.Top, r.Right - r.Left, r.Bottom - r.Top, 0x0014);  // NOZORDER | NOACTIVATE
                    m.Result = IntPtr.Zero;
                    return;
                case WM_SYSCOMMAND:
                    // Alt on its own would open the system menu in a strange place; Alt+Space still does.
                    if ((m.WParam.ToInt32() & 0xFFF0) == SC_KEYMENU && m.LParam == IntPtr.Zero) { m.Result = IntPtr.Zero; return; }
                    break;
                case WM_EXITSIZEMOVE:
                    Remember();
                    break;
            }
            base.WndProc(ref m);
        }

        int FrameThickness()
        {
            uint dpi = Dpi.Of(Handle);
            try { return Dpi.GetSystemMetricsForDpi(SM_CYSIZEFRAME, dpi) + Dpi.GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi); }
            catch { return (int)Math.Round(8 * dpi / 96.0); }
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            Tell();
        }

        protected override void OnActivated(EventArgs e) { active = true; base.OnActivated(e); Tell(); }
        protected override void OnDeactivate(EventArgs e) { active = false; base.OnDeactivate(e); Tell(); }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            Remember();
            base.OnFormClosing(e);
        }

        void Remember()
        {
            if (!IsHandleCreated) return;
            // Minimised keeps whether it was maximised: that is how it comes back.
            if (WindowState != FormWindowState.Minimized) placement.Maximized = WindowState == FormWindowState.Maximized;
            placement.Normal = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
            placement.Known = true;
            placement.Save(Program.StatePath);
        }

        // A line from a later launch (or the launcher's Quit).
        public void Command(string line)
        {
            Program.Note("command " + line);
            if (line == "close") { Close(); return; }
            if (!line.StartsWith("open ")) return;
            if (IsIconic(Handle)) ShowWindow(Handle, 9);  // SW_RESTORE: back to normal or maximised
            if (!Visible) Show();
            SetForegroundWindow(Handle);
            Activate();
            string destination = Program.Target(line.Substring(5).Trim());
            if (!Archer(destination)) return;
            page = destination;
            var core = view.CoreWebView2;
            if (core != null && !waiting && core.Source != destination) core.Navigate(destination);
        }

        public async void Start()
        {
            try
            {
                string data = string.IsNullOrEmpty(Program.WebViewData) ? Path.Combine(Path.GetTempPath(), "ArcherWindow-webview") : Program.WebViewData;
                var env = await CoreWebView2Environment.CreateAsync(null, data);
                await view.EnsureCoreWebView2Async(env);
            }
            catch (Exception error)
            {
                Program.Note("webview2 failed: " + error);
                Failed = true;
                Close();
                return;
            }
            var core = view.CoreWebView2;
            var settings = core.Settings;
            settings.AreBrowserAcceleratorKeysEnabled = Program.DebugMode;  // no reload, find, print, zoom keys
            settings.AreDevToolsEnabled = Program.DebugMode;
            settings.IsZoomControlEnabled = false;
            settings.IsStatusBarEnabled = false;
            settings.IsGeneralAutofillEnabled = false;
            settings.IsPasswordAutosaveEnabled = false;
            try { settings.IsSwipeNavigationEnabled = false; settings.IsPinchZoomEnabled = false; } catch { }
            try { settings.IsNonClientRegionSupportEnabled = true; } catch { }  // app-region: drag (runtime 123+)
            try { settings.IsReputationCheckingRequired = false; } catch { }    // a local page: no SmartScreen lookups

            // Before any of the page's own script: the page knows it is a window from its first paint.
            await core.AddScriptToExecuteOnDocumentCreatedAsync(
                "document.documentElement.classList.add('is-hosted');");

            core.NavigationStarting += (s, e) =>
            {
                if (Archer(e.Uri) || IsSplash(e.Uri)) return;
                e.Cancel = true;
                External(e.Uri);
            };
            core.NewWindowRequested += (s, e) => { e.Handled = true; External(e.Uri); };
            core.ContextMenuRequested += OnContextMenu;
            core.DocumentTitleChanged += (s, e) =>
            {
                string title = core.DocumentTitle;
                if (!string.IsNullOrEmpty(title) && !title.Contains("/") && !title.Contains("\\")) Text = title;
            };
            core.SourceChanged += (s, e) =>
            {
                // Hash moves between panes: the page to come back to after a reconnect.
                if (Archer(core.Source)) page = core.Source;
            };
            core.DOMContentLoaded += (s, e) => Tell();
            core.WebMessageReceived += (s, e) =>
            {
                string message;
                try { message = e.TryGetWebMessageAsString(); } catch (ArgumentException) { return; }
                OnPageMessage(message);
            };
            core.NavigationCompleted += (s, e) =>
            {
                Program.Note("navigated " + core.Source + " ok=" + e.IsSuccess + " " + e.WebErrorStatus);
                if (!e.IsSuccess && e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled && Archer(core.Source))
                {
                    Wait();  // Archer isn't answering: show the mark, not an error page
                    return;
                }
                Reveal();
            };
            var late = new System.Windows.Forms.Timer { Interval = 4000 };
            late.Tick += (s, e) => { late.Stop(); late.Dispose(); Reveal(); };
            late.Start();
            core.Navigate(Program.Url);
        }

        void Reveal()
        {
            if (revealed) return;
            revealed = true;
            Show();
            Activate();
        }

        // Archer stopped answering (a restart, or it quit): the splash, and a quiet /health check
        // every second until it is back.
        void Wait()
        {
            if (waiting) return;
            waiting = true;
            Program.Note("waiting for Archer");
            if (!string.IsNullOrEmpty(Program.Splash)) view.CoreWebView2.Navigate(Program.Splash);
            else Reveal();
            reconnect = new System.Windows.Forms.Timer { Interval = 1000 };
            bool asking = false;
            reconnect.Tick += (s, e) =>
            {
                if (asking) return;
                asking = true;
                ThreadPool.QueueUserWorkItem(_ =>
                {
                    bool up = Healthy();
                    try
                    {
                        BeginInvoke((Action)(() =>
                        {
                            asking = false;
                            if (!up || !waiting) return;
                            waiting = false;
                            reconnect.Stop();
                            reconnect.Dispose();
                            view.CoreWebView2.Navigate(page);
                        }));
                    }
                    catch { }
                });
            };
            reconnect.Start();
        }

        bool Healthy()
        {
            if (home == null) return false;
            try
            {
                var request = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + home.Port.ToString(CultureInfo.InvariantCulture) + "/health");
                request.Timeout = 900;
                request.Proxy = null;
                using (var response = (HttpWebResponse)request.GetResponse())
                    return response.StatusCode == HttpStatusCode.OK;
            }
            catch { return false; }
        }

        // Only Archer's own pages stay in the window; everything else belongs in the browser.
        bool Archer(string uri)
        {
            Uri candidate;
            if (home == null || string.IsNullOrEmpty(uri) || !Uri.TryCreate(uri, UriKind.Absolute, out candidate)) return false;
            return (candidate.Scheme == "http" || candidate.Scheme == "https")
                && string.Equals(candidate.Authority, home.Authority, StringComparison.OrdinalIgnoreCase);
        }

        static bool IsSplash(string uri)
        {
            if (string.IsNullOrEmpty(Program.Splash) || string.IsNullOrEmpty(uri)) return false;
            int hash = uri.IndexOf('#');
            string bare = hash < 0 ? uri : uri.Substring(0, hash);
            return string.Equals(bare, Program.Splash, StringComparison.OrdinalIgnoreCase);
        }

        // An app's menu: editing commands in a field or on a selection, and nothing anywhere else
        // (no Back, Reload, Save as, Print or Inspect).
        static readonly HashSet<string> Editing = new HashSet<string> { "undo", "redo", "cut", "copy", "paste", "pasteAndMatchStyle", "selectAll" };

        void OnContextMenu(object sender, CoreWebView2ContextMenuRequestedEventArgs e)
        {
            if (Program.DebugMode) return;
            var target = e.ContextMenuTarget;
            if (target == null || !(target.IsEditable || target.HasSelection)) { e.Handled = true; return; }
            var items = e.MenuItems;
            for (int i = items.Count - 1; i >= 0; i--)
            {
                var item = items[i];
                bool separator = item.Kind == CoreWebView2ContextMenuItemKind.Separator;
                if (!separator && !Editing.Contains(item.Name)) items.RemoveAt(i);
            }
            // No separator at either end or twice in a row.
            for (int i = items.Count - 1; i >= 0; i--)
            {
                bool separator = items[i].Kind == CoreWebView2ContextMenuItemKind.Separator;
                bool edge = i == 0 || i == items.Count - 1;
                bool doubled = i > 0 && items[i - 1].Kind == CoreWebView2ContextMenuItemKind.Separator;
                if (separator && (edge || doubled)) items.RemoveAt(i);
            }
            if (items.Count == 0) e.Handled = true;
        }

        void OnPageMessage(string message)
        {
            if (message == "minimize") WindowState = FormWindowState.Minimized;
            else if (message == "maximize") WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
            else if (message == "close") Close();
            else if (message == "drag") Grab(HTCAPTION);  // for a runtime without app-region support
            else if (message.StartsWith("resize:", StringComparison.Ordinal) && WindowState == FormWindowState.Normal)
            {
                string edge = message.Substring(7);
                Grab(edge == "top" ? HTTOP : edge == "topleft" ? HTTOPLEFT : edge == "topright" ? HTTOPRIGHT
                    : edge == "left" ? HTLEFT : edge == "right" ? HTRIGHT : edge == "bottom" ? HTBOTTOM
                    : edge == "bottomleft" ? HTBOTTOMLEFT : edge == "bottomright" ? HTBOTTOMRIGHT : HTCLIENT);
            }
        }

        // Hands a press on the page to Windows' own move or resize loop.
        void Grab(int hit)
        {
            // Only while the button is still down: a loop started after release would carry the
            // window until the next click.
            if (hit == HTCLIENT || Control.MouseButtons == MouseButtons.None) return;
            ReleaseCapture();
            SendMessage(Handle, WM_NCLBUTTONDOWN, new IntPtr(hit), IntPtr.Zero);
        }

        // The page draws the caption buttons: it needs to know the window's state and whether the
        // window is the active one (Windows dims an inactive caption).
        void Tell()
        {
            try
            {
                var core = view.CoreWebView2;
                if (core == null) return;
                core.PostWebMessageAsJson(string.Format("{{\"window\":{{\"maximized\":{0},\"active\":{1}}}}}",
                    WindowState == FormWindowState.Maximized ? "true" : "false",
                    active ? "true" : "false"));
            }
            catch { }
        }

        static void External(string uri)
        {
            if (uri.StartsWith("http://") || uri.StartsWith("https://") || uri.StartsWith("mailto:"))
                try { Process.Start(uri); } catch { }
        }
    }
}
