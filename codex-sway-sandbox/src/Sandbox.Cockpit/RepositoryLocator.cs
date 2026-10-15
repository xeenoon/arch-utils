namespace Sandbox.Cockpit;

public static class RepositoryLocator
{
    public static string Find(string configured)
    {
        if (!string.IsNullOrWhiteSpace(configured))
        {
            var candidate = Path.GetFullPath(configured, Directory.GetCurrentDirectory());
            if (File.Exists(Path.Combine(candidate, "sandbox")))
            {
                return candidate;
            }
            throw new InvalidOperationException($"RepositoryPath does not contain the sandbox launcher: {candidate}");
        }

        foreach (var start in new[] { Directory.GetCurrentDirectory(), AppContext.BaseDirectory })
        {
            for (var directory = new DirectoryInfo(start); directory is not null; directory = directory.Parent)
            {
                if (File.Exists(Path.Combine(directory.FullName, "sandbox")))
                {
                    return directory.FullName;
                }
            }
        }
        throw new InvalidOperationException("Could not locate the codex-sway-sandbox repository.");
    }
}
