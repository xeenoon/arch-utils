using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.Extensions.Options;

namespace Sandbox.Cockpit;

public sealed partial class SandboxService
{
    private readonly ProcessRunner _runner;
    private readonly TerminalRegistry _terminals;
    private readonly NotificationStore _notifications;
    private readonly RepositoryService _repositories;
    private readonly string _repository;
    private readonly string _sandbox;

    public SandboxService(
        ProcessRunner runner,
        TerminalRegistry terminals,
        NotificationStore notifications,
        RepositoryService repositories,
        IOptions<CockpitOptions> options)
    {
        _runner = runner;
        _terminals = terminals;
        _notifications = notifications;
        _repositories = repositories;
        _repository = RepositoryLocator.Find(options.Value.RepositoryPath);
        _sandbox = Path.Combine(_repository, "sandbox");
        if (!File.Exists(_sandbox))
        {
            throw new InvalidOperationException($"Sandbox launcher was not found at {_sandbox}.");
        }
    }

    public string RepositoryPath => _repository;

    public static bool IsValidName(string? name) =>
        name is not null && NamePattern().IsMatch(name) && name is not ("all" or "." or "..");

    public async Task<SandboxCatalog> CatalogAsync(CancellationToken cancellationToken = default)
    {
        var result = await _runner.RunAsync(
            _sandbox, ["catalog", "--json"], _repository, TimeSpan.FromSeconds(20), cancellationToken);
        EnsureSuccess(result);
        var catalog = JsonSerializer.Deserialize(result.Output, CockpitJsonContext.Default.SandboxCatalog)
            ?? throw new InvalidOperationException("The sandbox catalog returned no data.");
        var tmuxAttachments = await AttachedTmuxSessionsAsync(cancellationToken);
        return catalog with
        {
            Host = catalog.Host with
            {
                AttachedDevice = _terminals.GetOwner(TerminalRegistry.HostKey) is { } hostOwner
                    ? new AttachedDevice(hostOwner.Id, hostOwner.Label, hostOwner.AttachedAt)
                    : null,
            },
            Sandboxes = catalog.Sandboxes.Select(item => item with
            {
                AttachedDevice = _terminals.GetOwner(TerminalRegistry.SandboxKey(item.Name)) is { } owner
                    ? new AttachedDevice(owner.Id, owner.Label, owner.AttachedAt)
                    : tmuxAttachments.Contains($"sandbox-{item.Name}")
                        ? new AttachedDevice("local-tmux", "Local tmux client", DateTimeOffset.UtcNow)
                        : null,
            }).ToArray(),
        };
    }

    public async Task DetachTmuxClientsAsync(string name, CancellationToken cancellationToken = default)
    {
        ValidateName(name);
        if (!File.Exists("/usr/bin/tmux") && !File.Exists("/bin/tmux"))
        {
            return;
        }
        await _runner.RunAsync(
            "tmux", ["detach-client", "-s", $"sandbox-{name}"],
            _repository, TimeSpan.FromSeconds(5), cancellationToken);
    }

    public async Task<SandboxInfo?> FindAsync(string name, CancellationToken cancellationToken = default) =>
        (await CatalogAsync(cancellationToken)).Sandboxes.FirstOrDefault(item => item.Name == name);

    public async Task<SandboxCatalog> MutateAsync(string name, string action, CancellationToken cancellationToken = default)
    {
        ValidateName(name);
        var current = await FindAsync(name, cancellationToken)
            ?? throw new KeyNotFoundException($"No sandbox named '{name}' exists.");
        string[] arguments = action switch
        {
            "start" when current.State == "stopped" => ["--no-ssh", VariantFlag(current.Variant), name],
            "pause" when current.State == "running" => ["pause", name],
            "resume" when current.State == "paused" => ["resume", name],
            "start" or "pause" or "resume" => throw new InvalidOperationException(
                $"Cannot {action} sandbox '{name}' while it is {current.State}."),
            _ => throw new ArgumentException("Action must be start, pause, or resume.", nameof(action)),
        };
        arguments = arguments.Where(value => value.Length != 0).ToArray();
        var result = await _runner.RunInUserScopeAsync(
            _sandbox, arguments, _repository, TimeSpan.FromMinutes(3), cancellationToken);
        EnsureSuccess(result);
        await _notifications.AddAsync(
            "lifecycle", $"Sandbox {action}", $"{name} is being {PastTense(action)}.", name, cancellationToken);
        return await CatalogAsync(cancellationToken);
    }

    public async Task<SandboxCatalog> CreateAsync(CreateSandboxRequest request, CancellationToken cancellationToken = default)
    {
        if (!string.IsNullOrWhiteSpace(request.FolderPath))
        {
            return await CreateFromFolderAsync(request.FolderPath.Trim(), cancellationToken);
        }
        if (request.Profile is not ("desktop-manager" or "minimal"))
        {
            throw new ArgumentException("Profile must be desktop-manager or minimal.");
        }
        var variant = request.Variant switch
        {
            "baseline" => string.Empty,
            "wine" => "--wine",
            "android" => "--android",
            "ios" => "--ios",
            _ => throw new ArgumentException("Variant must be baseline, wine, android, or ios."),
        };
        var args = new List<string> { "--no-ssh", $"--profile={request.Profile}" };
        if (variant.Length != 0)
        {
            args.Add(variant);
        }
        string instance;
        if (request.Repositories is { Count: > 0 })
        {
            var paths = _repositories.Resolve(request.Repositories);
            args.AddRange(paths);
            var result = await _runner.RunInUserScopeAsync(_sandbox, args, _repository, TimeSpan.FromMinutes(10), cancellationToken);
            EnsureSuccess(result);
            var match = InstancePattern().Match(result.Text);
            instance = match.Success ? match.Groups[1].Value : Path.GetFileName(paths[0]);
        }
        else
        {
            ValidateName(request.Name);
            if (await FindAsync(request.Name, cancellationToken) is not null)
            {
                throw new InvalidOperationException($"Sandbox '{request.Name}' already exists.");
            }
            args.Add(request.Name);
            var result = await _runner.RunInUserScopeAsync(_sandbox, args, _repository, TimeSpan.FromMinutes(5), cancellationToken);
            EnsureSuccess(result);
            instance = request.Name;
        }
        await _notifications.AddAsync(
            "lifecycle", "Sandbox created", $"{instance} is ready.", instance, cancellationToken);
        return await CatalogAsync(cancellationToken);
    }

    // Launch a "plain" sandbox on an arbitrary host folder (no forge, no PR skill),
    // via `./sandbox --no-ssh open-folder <path>`. Folders outside the user's home
    // need sudo to read and so cannot be launched by this non-interactive service —
    // the caller is told to run it from the Laptop terminal instead.
    public async Task<SandboxCatalog> CreateFromFolderAsync(string folderPath, CancellationToken cancellationToken = default)
    {
        if (!Path.IsPathRooted(folderPath))
        {
            throw new ArgumentException("Folder path must be an absolute path.");
        }
        var full = Path.GetFullPath(folderPath);
        if (!Directory.Exists(full))
        {
            throw new ArgumentException($"No such folder on the host: {full}");
        }
        var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var underHome = !string.IsNullOrEmpty(home) &&
            (string.Equals(full, home, StringComparison.Ordinal) ||
             full.StartsWith(home + Path.DirectorySeparatorChar, StringComparison.Ordinal));
        if (!underHome)
        {
            throw new InvalidOperationException(
                $"'{full}' is outside your home folder. Launch it from the Laptop terminal with sudo: " +
                $"sudo ./sandbox open-folder \"{full}\"");
        }
        var result = await _runner.RunInUserScopeAsync(
            _sandbox, ["--no-ssh", "open-folder", full], _repository, TimeSpan.FromMinutes(5), cancellationToken);
        EnsureSuccess(result);
        var instance = InstancePattern().Match(result.Text) is { Success: true } match
            ? match.Groups[1].Value
            : Path.GetFileName(full);
        await _notifications.AddAsync(
            "lifecycle", "Sandbox created", $"{instance} opened on {full} (plain mode).", instance, cancellationToken);
        return await CatalogAsync(cancellationToken);
    }

    // Pending change requests raised by plain sandboxes (`./sandbox changes --json`).
    public async Task<ChangeRequestList> ListChangeRequestsAsync(CancellationToken cancellationToken = default)
    {
        var result = await _runner.RunAsync(
            _sandbox, ["changes", "--json"], _repository, TimeSpan.FromSeconds(15), cancellationToken);
        EnsureSuccess(result);
        return JsonSerializer.Deserialize(result.Output, CockpitJsonContext.Default.ChangeRequestList)
            ?? new ChangeRequestList([]);
    }

    // Discard a pending change request. Safe/non-privileged (it only flips the
    // request's status); accepting stays a sudo shell action, never an API call.
    public async Task RejectChangeAsync(string name, CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(name) || !ChangeRequestNamePattern().IsMatch(name))
        {
            throw new ArgumentException("Invalid change request name.");
        }
        var result = await _runner.RunAsync(
            _sandbox, ["reject", name], _repository, TimeSpan.FromSeconds(15), cancellationToken);
        EnsureSuccess(result);
    }

    public async Task<byte[]> CaptureAsync(string name, CancellationToken cancellationToken = default)
    {
        ValidateName(name);
        var current = await FindAsync(name, cancellationToken)
            ?? throw new KeyNotFoundException($"No sandbox named '{name}' exists.");
        if (current.State != "running" || !current.ViewAvailable)
        {
            throw new InvalidOperationException($"Sandbox '{name}' does not have a running desktop.");
        }
        var capture = Path.Combine(_repository, "scripts", "capture");
        var result = await _runner.RunAsync(capture, [name], _repository, TimeSpan.FromSeconds(30), cancellationToken);
        EnsureSuccess(result);
        if (result.Output.Length < 8 || !result.Output.AsSpan(0, 8).SequenceEqual("\x89PNG\r\n\x1a\n"u8))
        {
            throw new InvalidOperationException("The sandbox did not return a valid PNG screenshot.");
        }
        return result.Output;
    }

    // A null/empty name targets the host (laptop) clipboard; a valid name targets
    // that sandbox's clipboard over SSH. Both go through scripts/clip.
    public async Task<string> ReadClipboardTextAsync(string? name, CancellationToken cancellationToken = default)
    {
        var target = ResolveClipboardTarget(name);
        var clip = Path.Combine(_repository, "scripts", "clip");
        var result = await _runner.RunAsync(clip, ["read", target], _repository, TimeSpan.FromSeconds(15), cancellationToken);
        EnsureSuccess(result);
        return result.Text;
    }

    public async Task WriteClipboardImageAsync(string? name, byte[] image, CancellationToken cancellationToken = default)
    {
        var mime = DetectImageMime(image)
            ?? throw new ArgumentException("Clipboard image must be a PNG or JPEG.");
        var target = ResolveClipboardTarget(name);
        var clip = Path.Combine(_repository, "scripts", "clip");
        var temp = Path.Combine(Path.GetTempPath(), $"cockpit-clip-{Guid.NewGuid():N}");
        await File.WriteAllBytesAsync(temp, image, cancellationToken);
        try
        {
            var result = await _runner.RunAsync(
                clip, ["put-image", target, temp, mime], _repository, TimeSpan.FromSeconds(30), cancellationToken);
            EnsureSuccess(result);
        }
        finally
        {
            try { File.Delete(temp); } catch (IOException) { }
        }
    }

    // Executable/keyword names available on the target shell, feeding the
    // cockpit's smart completion bar. A null name targets the host.
    public async Task<IReadOnlyList<string>> ListCommandsAsync(string? name, CancellationToken cancellationToken = default)
    {
        var target = ResolveClipboardTarget(name);
        var complete = Path.Combine(_repository, "scripts", "complete");
        var result = await _runner.RunAsync(complete, ["commands", target], _repository, TimeSpan.FromSeconds(15), cancellationToken);
        EnsureSuccess(result);
        return result.Text
            .Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .Where(entry => entry.Length is > 0 and <= 64)
            .Distinct(StringComparer.Ordinal)
            .Take(6000)
            .ToArray();
    }

    private string ResolveClipboardTarget(string? name)
    {
        if (string.IsNullOrEmpty(name))
        {
            return "--host";
        }
        ValidateName(name);
        return name;
    }

    private static string? DetectImageMime(ReadOnlySpan<byte> image) => image switch
    {
        [0x89, (byte)'P', (byte)'N', (byte)'G', 0x0D, 0x0A, 0x1A, 0x0A, ..] => "image/png",
        [0xFF, 0xD8, 0xFF, ..] => "image/jpeg",
        _ => null,
    };

    public void ValidateName(string name)
    {
        if (!IsValidName(name))
        {
            throw new ArgumentException("Invalid sandbox name.", nameof(name));
        }
    }

    private static string VariantFlag(string variant) => variant == "baseline" ? string.Empty : $"--{variant}";

    private async Task<HashSet<string>> AttachedTmuxSessionsAsync(CancellationToken cancellationToken)
    {
        if (!File.Exists("/usr/bin/tmux") && !File.Exists("/bin/tmux"))
        {
            return [];
        }
        var result = await _runner.RunAsync(
            "tmux", ["list-clients", "-F", "#{session_name}"],
            _repository, TimeSpan.FromSeconds(5), cancellationToken);
        if (result.ExitCode != 0)
        {
            return [];
        }
        return result.Text.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
            .ToHashSet(StringComparer.Ordinal);
    }
    private static string PastTense(string action) => action switch
    {
        "start" => "started",
        "pause" => "paused",
        "resume" => "resumed",
        _ => action,
    };

    private static void EnsureSuccess(CommandResult result)
    {
        if (result.ExitCode != 0)
        {
            throw new InvalidOperationException(result.Error.Trim() is { Length: > 0 } error
                ? error
                : $"Sandbox command failed with exit code {result.ExitCode}.");
        }
    }

    [GeneratedRegex("^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$", RegexOptions.CultureInvariant)]
    private static partial Regex NamePattern();

    [GeneratedRegex("^[a-z0-9][a-z0-9-]{0,63}$", RegexOptions.CultureInvariant)]
    private static partial Regex ChangeRequestNamePattern();

    [GeneratedRegex("^instance=([A-Za-z0-9][A-Za-z0-9_.-]{0,63})$", RegexOptions.Multiline | RegexOptions.CultureInvariant)]
    private static partial Regex InstancePattern();
}
