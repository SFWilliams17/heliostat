# Moves and clicks the PC's real mouse for tools/screen-delay.mjs, so a test can drive any client window (Moonlight,
# or Chrome showing Heliostat) the way a person would. Reads one command a line on stdin, answers one line on stdout:
#
#   window <process id>    the process's main window: client area origin and size, in physical pixels
#   front <process id>     brings that window to the front
#   move <x> <y>           moves the pointer to screen pixel (x, y) through SendInput; answers the time just before
#   click <x> <y>          moves there and clicks the left button
#   time                   the clock now
#
# Times are milliseconds since 1970 from GetSystemTimePreciseAsFileTime (sub-microsecond), the same epoch as a Chrome
# page's performance.timeOrigin + performance.now(); screen-delay.mjs measures the offset between the two clocks
# rather than trusting it. The real mouse moves while this runs: do not touch the mouse during a test.
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class WinInput {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
  [StructLayout(LayoutKind.Sequential)] struct MOUSEINPUT { public int dx, dy; public uint data, flags, time; public IntPtr extra; }
  [StructLayout(LayoutKind.Sequential)] struct INPUT { public uint type; public MOUSEINPUT mi; }   // 40 bytes on 64-bit, as SendInput wants
  [DllImport("user32.dll")] static extern uint SendInput(uint n, INPUT[] inputs, int size);
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
  [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr h, ref POINT p);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("kernel32.dll")] static extern void GetSystemTimePreciseAsFileTime(out long t);
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int a, out RECT r, int size);
  const uint MOVE = 0x0001, LEFTDOWN = 0x0002, LEFTUP = 0x0004, ABSOLUTE = 0x8000, VIRTUALDESK = 0x4000;
  public static double Now() { long t; GetSystemTimePreciseAsFileTime(out t); return (t - 116444736000000000L) / 10000.0; }
  static INPUT Mouse(int x, int y, uint flags) {
    int vx = GetSystemMetrics(76), vy = GetSystemMetrics(77), vw = GetSystemMetrics(78), vh = GetSystemMetrics(79);
    INPUT i = new INPUT(); i.type = 0;
    i.mi.dx = (int)Math.Round((x - vx) * 65535.0 / (vw - 1)); i.mi.dy = (int)Math.Round((y - vy) * 65535.0 / (vh - 1));
    i.mi.flags = flags | MOVE | ABSOLUTE | VIRTUALDESK; return i;
  }
  public static double Move(int x, int y) {
    INPUT[] a = { Mouse(x, y, 0) }; double t = Now(); SendInput(1, a, Marshal.SizeOf(typeof(INPUT))); return t;
  }
  public static double Click(int x, int y) {
    INPUT[] a = { Mouse(x, y, 0), Mouse(x, y, LEFTDOWN), Mouse(x, y, LEFTUP) };
    double t = Now(); SendInput(3, a, Marshal.SizeOf(typeof(INPUT))); return t;
  }
}
'@
# Physical pixels everywhere (DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2).
[WinInput]::SetProcessDpiAwarenessContext([IntPtr]::new(-4)) | Out-Null

function Get-Handle([int]$id) { (Get-Process -Id $id).MainWindowHandle }
[Console]::Out.WriteLine('ready')
while ($null -ne ($line = [Console]::In.ReadLine())) {
  if (-not $line.Trim()) { continue }
  $w = $line.Trim() -split '\s+'
  try {
    switch ($w[0]) {
      'window' {
        $h = Get-Handle $w[1]; $r = New-Object WinInput+RECT; [WinInput]::GetClientRect($h, [ref]$r) | Out-Null
        $p = New-Object WinInput+POINT; [WinInput]::ClientToScreen($h, [ref]$p) | Out-Null
        $f = New-Object WinInput+RECT; [WinInput]::DwmGetWindowAttribute($h, 9, [ref]$f, 16) | Out-Null
        $answer = "window $($p.X) $($p.Y) $($r.R) $($r.B) $($f.L) $($f.T)"
      }
      'front' { $h = Get-Handle $w[1]; [WinInput]::ShowWindow($h, 9) | Out-Null; [WinInput]::SetForegroundWindow($h) | Out-Null; $answer = 'front' }
      'move' { $answer = 'moved {0:F3}' -f [WinInput]::Move([int]$w[1], [int]$w[2]) }
      'click' { $answer = 'clicked {0:F3}' -f [WinInput]::Click([int]$w[1], [int]$w[2]) }
      'time' { $answer = 'time {0:F3}' -f [WinInput]::Now() }
      default { $answer = "error unknown command $($w[0])" }
    }
  } catch { $answer = "error $($_.Exception.Message -replace '\s+', ' ')" }
  [Console]::Out.WriteLine($answer)
}
