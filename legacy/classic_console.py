"""Use the local Windows PowerShell palette for this console only."""
import ctypes as c
from ctypes import wintypes as w

class Coord(c.Structure):
    _fields_ = [("X", w.SHORT), ("Y", w.SHORT)]

class Rect(c.Structure):
    _fields_ = [(name,w.SHORT) for name in ("Left","Top","Right","Bottom")]

class Screen(c.Structure):
    _fields_ = [("size",w.DWORD),("buffer",Coord),("cursor",Coord),("attr",w.WORD),
                ("window",Rect),("maximum",Coord),("popup",w.WORD),("fullscreen",w.BOOL),
                ("palette",w.DWORD*16)]

class Font(c.Structure):
    _fields_ = [("size",w.DWORD),("index",w.DWORD),("cell",Coord),("family",w.UINT),
                ("weight",w.UINT),("face",w.WCHAR*32)]

def configure():
    kernel = c.WinDLL("kernel32",use_last_error=True)
    kernel.GetStdHandle.restype = w.HANDLE
    handle = w.HANDLE(kernel.GetStdHandle(-11))
    kernel.SetConsoleTitleW("Obliterated CLI")
    font = Font(c.sizeof(Font))
    if kernel.GetCurrentConsoleFontEx(handle,False,c.byref(font)):
        font.face = "Lucida Console"
        font.cell = Coord(0,18)
        font.weight = 400
        kernel.SetCurrentConsoleFontEx(handle,False,c.byref(font))
    screen = Screen(c.sizeof(Screen))
    if kernel.GetConsoleScreenBufferInfoEx(handle,c.byref(screen)):
        screen.palette[5] = 0x562401
        screen.palette[6] = 0xF0EDEE
        screen.attr = 0x56
        screen.window.Right += 1
        screen.window.Bottom += 1
        kernel.SetConsoleScreenBufferInfoEx(handle,c.byref(screen))
        kernel.SetConsoleTextAttribute(handle,0x56)
        count = screen.buffer.X * screen.buffer.Y
        written = w.DWORD()
        kernel.FillConsoleOutputAttribute(handle,0x56,count,Coord(0,0),c.byref(written))
