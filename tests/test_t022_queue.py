"""Focused Windows STA fixture for the U04 source, independent of shared Program.cs.

Run only in the Phase B exclusive slot. No provider, user database, or actual
execution is used. The temporary project links the exact owned C# files.
"""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]


class T022QueueTests(unittest.TestCase):
    def test_wpf_queue_contract_and_view(self):
        if os.name != "nt":
            self.skipTest("WPF STA fixture requires Windows")
        dotnet = shutil.which("dotnet")
        self.assertIsNotNone(dotnet, "Phase B requires installed .NET 10 SDK")
        with tempfile.TemporaryDirectory(prefix="yonglink-u04-fixture-") as tmp:
            folder = pathlib.Path(tmp)
            project = ET.Element("Project", Sdk="Microsoft.NET.Sdk")
            props = ET.SubElement(project, "PropertyGroup")
            for key, val in {
                "OutputType": "Exe", "TargetFramework": "net10.0-windows",
                "UseWPF": "true", "Nullable": "enable", "ImplicitUsings": "disable",
            }.items():
                ET.SubElement(props, key).text = val
            sources = ET.SubElement(project, "ItemGroup")
            for name in ("T022QueueModel.cs", "T022QueueView.cs", "T022QueueSelfTest.cs"):
                ET.SubElement(sources, "Compile", Include=str(ROOT / "desktop" / name), Link=name)
            ET.SubElement(sources, "Page", Include=str(ROOT / "desktop" / "Styles.xaml"), Link="Styles.xaml")
            for font in (ROOT / "desktop" / "assets" / "fonts").glob("*.ttf"):
                ET.SubElement(sources, "Resource", Include=str(font), Link="assets/fonts/" + font.name)
            csproj = folder / "QueueFixture.csproj"
            ET.ElementTree(project).write(csproj, encoding="utf-8", xml_declaration=True)
            (folder / "Program.cs").write_text(
                """using System;
using System.Windows;
namespace YongLink;
internal sealed partial class MainWindow : Window {
    private MessageBoxResult ThemedDialog(Window owner,string message,string title,MessageBoxButton buttons)
        => throw new InvalidOperationException("Fixture must inject confirmation");
}
internal static class Program {
    [STAThread] static int Main() {
        var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
        app.Resources.MergedDictionaries.Add(new ResourceDictionary{Source=new Uri("Styles.xaml",UriKind.Relative)});
        try{T022QueueSelfTest.Verify();}
        finally{app.Shutdown();}
        Console.WriteLine("T022 U04 queue fixture PASS");
        return 0;
    }
}
""", encoding="utf-8")
            env = dict(os.environ, DOTNET_CLI_HOME=str(folder / "cli"),
                       DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1", DOTNET_CLI_TELEMETRY_OPTOUT="1",
                       DOTNET_NOLOGO="1", T022_QUEUE_SOURCE=str(ROOT))
            result = subprocess.run(
                [dotnet, "run", "--project", str(csproj), "-c", "Release", "--disable-build-servers", "-p:UseSharedCompilation=false"],
                cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=180,
            )
            output = result.stdout + "\n" + result.stderr
            evidence = os.environ.get("T022_QUEUE_EVIDENCE")
            if evidence:
                pathlib.Path(evidence, "fixture-assertions-latest.txt").write_text(output, encoding="utf-8")
            print(output, flush=True)
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("T022 U04 queue fixture PASS", output)


if __name__ == "__main__":
    unittest.main()
