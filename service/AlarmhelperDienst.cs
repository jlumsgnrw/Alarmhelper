// Windows-Dienst für den Alarmhelper: startet "python -m alarmhelper", startet ihn bei
// einem Absturz neu und beendet ihn beim Stoppen des Dienstes.
// Wird von install-service.ps1 mit dem csc.exe des .NET Framework übersetzt (C# 5).
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.ServiceProcess;
using System.Text;
using System.Threading;

public class AlarmhelperDienst : ServiceBase
{
    private readonly ManualResetEvent stopping = new ManualResetEvent(false);
    private readonly object gate = new object();
    private Process child;
    private Thread supervisor;
    private StreamWriter log;

    private static string Setting(string variable, string fallback)
    {
        string value = Environment.GetEnvironmentVariable(variable);
        return string.IsNullOrEmpty(value) ? fallback : value;
    }

    public AlarmhelperDienst()
    {
        ServiceName = "Alarmhelper";
        CanShutdown = true;
    }

    public static void Main(string[] args)
    {
        if (args.Length > 0 && args[0] == "--console")
        {
            // Zum Testen ohne Dienstinstallation; Enter beendet.
            AlarmhelperDienst d = new AlarmhelperDienst();
            d.OnStart(args);
            Console.ReadLine();
            d.OnStop();
            return;
        }
        ServiceBase.Run(new AlarmhelperDienst());
    }

    protected override void OnStart(string[] args)
    {
        supervisor = new Thread(Supervise);
        supervisor.IsBackground = true;
        supervisor.Start();
    }

    protected override void OnStop()
    {
        stopping.Set();
        lock (gate)
        {
            try { if (child != null && !child.HasExited) child.Kill(); }
            catch (Exception e) { Write("Beenden fehlgeschlagen: " + e.Message); }
        }
        supervisor.Join(10000);
    }

    protected override void OnShutdown()
    {
        OnStop();
    }

    private void Write(string line)
    {
        if (line == null) return;
        lock (gate)
        {
            if (log == null) return;
            try
            {
                if (log.BaseStream.Length > 5 * 1024 * 1024) log.BaseStream.SetLength(0);
                log.WriteLine(line);
            }
            catch (IOException) { }
        }
    }

    private void Supervise()
    {
        string app = Setting("ALARMHELPER_APP", Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location));
        string data = Setting("ALARMHELPER_DATA", Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "Alarmhelper"));
        string python = Setting("ALARMHELPER_PYTHON", Path.Combine(app, @"python\python.exe"));
        Directory.CreateDirectory(data);
        FileStream stream = new FileStream(Path.Combine(data, "dienst.log"), FileMode.Append, FileAccess.Write,
            FileShare.ReadWrite);
        log = new StreamWriter(stream, new UTF8Encoding(false));
        log.AutoFlush = true;

        int quickFailures = 0;
        while (!stopping.WaitOne(0))
        {
            DateTime started = DateTime.Now;
            try
            {
                ProcessStartInfo info = new ProcessStartInfo(python, "-B -X utf8 -m alarmhelper");
                info.WorkingDirectory = app;
                info.UseShellExecute = false;
                info.CreateNoWindow = true;
                info.RedirectStandardOutput = true;
                info.RedirectStandardError = true;
                // Eigene, sofort geschlossene Eingabe: ein geerbter Handle kann Python beim Start blockieren.
                info.RedirectStandardInput = true;
                info.StandardOutputEncoding = Encoding.UTF8;
                info.StandardErrorEncoding = Encoding.UTF8;
                info.EnvironmentVariables["ALARMHELPER_DATA"] = data;
                Process process = new Process();
                process.StartInfo = info;
                process.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { Write(e.Data); };
                process.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { Write(e.Data); };
                lock (gate)
                {
                    if (stopping.WaitOne(0)) break;
                    process.Start();
                    child = process;
                    process.StandardInput.Close();
                }
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                process.WaitForExit();
                Write(DateTime.Now + " Alarmhelper beendet, Code " + process.ExitCode);
            }
            catch (Exception e)
            {
                Write(DateTime.Now + " Start fehlgeschlagen: " + e.Message);
            }
            quickFailures = (DateTime.Now - started).TotalSeconds < 30 ? quickFailures + 1 : 0;
            // Bei dauerhaftem Fehler (z. B. in config.toml) nicht im Sekundentakt neu starten.
            stopping.WaitOne(quickFailures > 3 ? 60000 : 5000);
        }
        lock (gate) { log.Dispose(); log = null; }
    }
}
