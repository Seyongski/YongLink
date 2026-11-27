using System;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json;

namespace YongLink;

internal static class Shortcut
{
    [StructLayout(LayoutKind.Sequential)]
    struct PropertyKey { public Guid fmtid; public uint pid; }
    [StructLayout(LayoutKind.Explicit,Size=24)]
    struct PropVariant { [FieldOffset(0)]public ushort vt; [FieldOffset(8)]public IntPtr ptr; }
    [ComImport,Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore {
        [PreserveSig]int GetCount(out uint count);
        [PreserveSig]int GetAt(uint i,out PropertyKey key);
        [PreserveSig]int GetValue(ref PropertyKey key,out PropVariant value);
        [PreserveSig]int SetValue(ref PropertyKey key,ref PropVariant value);
        [PreserveSig]int Commit();
    }
    [DllImport("shell32.dll",CharSet=CharSet.Unicode)]
    static extern int SHGetPropertyStoreFromParsingName(string path,IntPtr bind,uint flags,ref Guid iid,[MarshalAs(UnmanagedType.Interface)]out IPropertyStore store);
    static string Quote(string s)=>"\""+s.Replace("\"","")+"\"";
    public static void ApplyArgs(string[] args){
        for(int i=0;i+1<args.Length;i++){
            if(args[i]=="--python")Environment.SetEnvironmentVariable("YONGLINK_PYTHON_EXE",args[++i]);
            else if(args[i]=="--agy")Environment.SetEnvironmentVariable("YONGLINK_AGY_EXE",args[++i]);
            else if(args[i]=="--shortcut-dir")Environment.SetEnvironmentVariable("YONGLINK_SHORTCUT_DIR",args[++i]);
        }
    }
    public static void Create()
    {
        var dir=Environment.GetEnvironmentVariable("YONGLINK_SHORTCUT_DIR")??Environment.GetFolderPath(Environment.SpecialFolder.Programs);
        if(string.IsNullOrWhiteSpace(dir)){using var registryKey=Microsoft.Win32.Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders");dir=registryKey?.GetValue("Programs") as string??"";}
        if(string.IsNullOrWhiteSpace(dir))throw new InvalidOperationException("Start Menu folder unavailable; use --shortcut-dir");
        Directory.CreateDirectory(dir);
        string path=Path.Combine(dir,"YongLink.lnk");
        var shellType=Type.GetTypeFromProgID("WScript.Shell")??throw new InvalidOperationException("Windows shell unavailable");
        dynamic shell=Activator.CreateInstance(shellType)!;
        dynamic link=shell.CreateShortcut(path);
        link.TargetPath=Environment.ProcessPath!;
        link.WorkingDirectory=AppContext.BaseDirectory;
        link.Description="YongLink AI Workspace";
        link.IconLocation=AppIdentity.IconPath+",0";
        string py=Bridge.IsPackaged?"":Environment.GetEnvironmentVariable("YONGLINK_PYTHON_EXE")??"";
        string agy=Environment.GetEnvironmentVariable("YONGLINK_AGY_EXE")??"";
        link.Arguments=(py.Length>0?"--python "+Quote(py):"")+(agy.Length>0?" --agy "+Quote(agy):"");
        link.Save();
        var iid=typeof(IPropertyStore).GUID;
        Marshal.ThrowExceptionForHR(SHGetPropertyStoreFromParsingName(path,IntPtr.Zero,2,ref iid,out var store));
        var key=new PropertyKey{fmtid=new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"),pid=5};
        var value=new PropVariant{vt=31,ptr=Marshal.StringToCoTaskMemUni(AppIdentity.Id)};
        try{Marshal.ThrowExceptionForHR(store.SetValue(ref key,ref value));Marshal.ThrowExceptionForHR(store.Commit());}
        finally{Marshal.FreeCoTaskMem(value.ptr);Marshal.ReleaseComObject(store);}
        Marshal.ReleaseComObject(link);Marshal.ReleaseComObject(shell);
        File.WriteAllText(Path.Combine(AppContext.BaseDirectory,"shortcut-result.txt"),"PASS: YongLink Start Menu shortcut and AppUserModelID "+AppIdentity.Id+"\n"+path);
    }
}
