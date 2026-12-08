// OCR-ify.exe: a tiny launcher for the portable bundle.
// Starts python\pythonw.exe -m ocrify (no console window) from the folder this exe lives in.
// Built by packaging/windows/build_portable.ps1 with the C# compiler that ships with Windows.

using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("OCR-ify")]
[assembly: System.Reflection.AssemblyProduct("OCR-ify")]
[assembly: System.Reflection.AssemblyDescription("PDFs and images to printable A4, locally")]
[assembly: System.Reflection.AssemblyVersion("1.0.0.0")]

static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string pythonw = Path.Combine(root, "python", "pythonw.exe");
        if (!File.Exists(pythonw))
        {
            MessageBox.Show(
                "OCR-ify's Python runtime was not found:\n" + pythonw +
                "\n\nPlease extract the whole OCR-ify folder from the zip and start OCR-ify.exe from there.",
                "OCR-ify", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }

        string[] quoted = Array.ConvertAll(args, a => "\"" + a.Replace("\"", "\\\"") + "\"");
        var psi = new ProcessStartInfo(pythonw, "-m ocrify " + string.Join(" ", quoted));
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;
        try
        {
            Process.Start(psi);
        }
        catch (Exception ex)
        {
            MessageBox.Show("Could not start OCR-ify:\n" + ex.Message, "OCR-ify",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        return 0;
    }
}
