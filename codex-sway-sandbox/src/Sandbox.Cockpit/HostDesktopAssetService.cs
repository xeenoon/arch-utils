using System.Diagnostics;

namespace Sandbox.Cockpit;

public sealed class HostDesktopAssetService
{
    private static readonly IReadOnlyDictionary<string, string> FontPatterns =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["regular"] = "monospace:style=Regular",
            ["bold"] = "monospace:style=Bold",
            ["italic"] = "monospace:style=Italic",
            ["bold-italic"] = "monospace:style=Bold Italic",
        };

    private readonly IReadOnlyDictionary<string, string> _paths;
    private readonly IReadOnlyDictionary<string, string> _swayPaths;

    public HostDesktopAssetService()
    {
        _paths = FontPatterns.ToDictionary(
            item => item.Key,
            item => ResolveFont(item.Value),
            StringComparer.Ordinal);
        _swayPaths = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["regular"] = ResolveFont("Adwaita Sans:style=Regular"),
            ["italic"] = ResolveFont("Adwaita Sans:style=Italic"),
        };
        WallpaperPath = ResolveSwayWallpaper();
    }

    public bool TryGetPath(string style, out string path) => _paths.TryGetValue(style, out path!);
    public bool TryGetSwayPath(string style, out string path) => _swayPaths.TryGetValue(style, out path!);
    public string WallpaperPath { get; }

    private static string ResolveFont(string pattern)
    {
        var startInfo = new ProcessStartInfo("/usr/bin/fc-match")
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
        };
        startInfo.ArgumentList.Add("-f");
        startInfo.ArgumentList.Add("%{file}\n");
        startInfo.ArgumentList.Add(pattern);
        using var process = Process.Start(startInfo)
            ?? throw new InvalidOperationException("Could not start fc-match.");
        var path = process.StandardOutput.ReadLine()?.Trim() ?? string.Empty;
        process.WaitForExit();
        if (process.ExitCode != 0 || !File.Exists(path))
        {
            throw new InvalidOperationException($"Fontconfig could not resolve the host font '{pattern}'.");
        }
        return path;
    }

    private static string ResolveSwayWallpaper()
    {
        var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var config = Path.Combine(home, ".config", "sway", "config");
        foreach (var line in File.ReadLines(config))
        {
            var fields = line.Trim().Split(' ', StringSplitOptions.RemoveEmptyEntries);
            if (fields is ["output", "*", "bg", var configured, _, ..])
            {
                var expanded = configured.StartsWith("~/", StringComparison.Ordinal)
                    ? Path.Combine(home, configured[2..])
                    : configured;
                var path = Path.GetFullPath(expanded);
                if (File.Exists(path))
                {
                    return path;
                }
            }
        }
        throw new InvalidOperationException("The active Sway wallpaper could not be resolved.");
    }
}
