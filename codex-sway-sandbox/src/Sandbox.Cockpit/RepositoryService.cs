using Microsoft.Extensions.Options;

namespace Sandbox.Cockpit;

public sealed class RepositoryService
{
    private const int MaximumSelection = 10;
    private readonly string _root;

    public RepositoryService(IOptions<CockpitOptions> options)
    {
        var sandboxRepository = RepositoryLocator.Find(options.Value.RepositoryPath);
        _root = string.IsNullOrWhiteSpace(options.Value.RepositoryRoot)
            ? Directory.GetParent(sandboxRepository)?.FullName
                ?? throw new InvalidOperationException("The sandbox repository has no parent directory.")
            : Path.GetFullPath(options.Value.RepositoryRoot, sandboxRepository);
        if (!Directory.Exists(_root))
        {
            throw new InvalidOperationException($"RepositoryRoot does not exist: {_root}");
        }
    }

    public RepositoryCatalog Catalog() => new(ListRepositories());

    public IReadOnlyList<string> Resolve(IReadOnlyList<string> ids)
    {
        if (ids.Count is < 1 or > MaximumSelection)
        {
            throw new ArgumentException($"Select between 1 and {MaximumSelection} repositories.", nameof(ids));
        }

        var available = ListRepositories().ToDictionary(repository => repository.Id, StringComparer.Ordinal);
        var selected = new List<string>(ids.Count);
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var id in ids)
        {
            if (string.IsNullOrEmpty(id) || !seen.Add(id) || !available.ContainsKey(id))
            {
                throw new ArgumentException($"Repository selection '{id}' is invalid.", nameof(ids));
            }
            selected.Add(Path.Combine(_root, id));
        }
        return selected;
    }

    private IReadOnlyList<GitRepositoryInfo> ListRepositories()
    {
        var repositories = new List<GitRepositoryInfo>();
        var options = new EnumerationOptions
        {
            IgnoreInaccessible = true,
            RecurseSubdirectories = false,
            AttributesToSkip = FileAttributes.ReparsePoint,
        };
        foreach (var directory in Directory.EnumerateDirectories(_root, "*", options))
        {
            var git = Path.Combine(directory, ".git");
            if (!Directory.Exists(git) && !File.Exists(git))
            {
                continue;
            }
            var name = Path.GetFileName(directory);
            repositories.Add(new GitRepositoryInfo(name, name, ReadBranch(git)));
        }
        return repositories.OrderBy(repository => repository.Name, StringComparer.OrdinalIgnoreCase).ToArray();
    }

    private static string ReadBranch(string gitPath)
    {
        try
        {
            var metadata = gitPath;
            if (File.Exists(gitPath))
            {
                var pointer = File.ReadAllText(gitPath).Trim();
                if (!pointer.StartsWith("gitdir:", StringComparison.OrdinalIgnoreCase))
                {
                    return "unknown";
                }
                metadata = Path.GetFullPath(pointer[7..].Trim(), Path.GetDirectoryName(gitPath)!);
            }
            var head = File.ReadAllText(Path.Combine(metadata, "HEAD")).Trim();
            const string prefix = "ref: refs/heads/";
            return head.StartsWith(prefix, StringComparison.Ordinal) ? head[prefix.Length..] : "detached";
        }
        catch (IOException)
        {
            return "unknown";
        }
        catch (UnauthorizedAccessException)
        {
            return "unknown";
        }
    }
}
