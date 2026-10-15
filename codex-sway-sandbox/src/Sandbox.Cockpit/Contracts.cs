using System.Text.Json.Serialization;

namespace Sandbox.Cockpit;

public sealed record HostCapacity(long MemoryBytes, int CpuCount);
public sealed record HostInfo(string Name, HostCapacity Capacity, AttachedDevice? AttachedDevice = null);
public sealed record AttachedDevice(string Id, string Label, DateTimeOffset AttachedAt);

public sealed record SandboxInfo(
    string Name,
    string State,
    string Variant,
    string Profile,
    string DisplaySize,
    AttachedDevice? AttachedDevice,
    bool ViewAvailable);

public sealed record SandboxCatalog(int Version, HostInfo Host, IReadOnlyList<SandboxInfo> Sandboxes);

public sealed record LifecycleRequest(string Action);
public sealed record DetachTerminalRequest(string Kind, string Name, string DeviceId);
public sealed record CreateSandboxRequest(
    string Name = "",
    string Variant = "baseline",
    string Profile = "desktop-manager",
    IReadOnlyList<string>? Repositories = null,
    string? FolderPath = null);
public sealed record ChangeRequest(string Name, string Instance, string Folder, string Description, DateTimeOffset? CreatedAt);
public sealed record ChangeRequestList(IReadOnlyList<ChangeRequest> Requests);
public sealed record GitRepositoryInfo(string Id, string Name, string Branch);
public sealed record RepositoryCatalog(IReadOnlyList<GitRepositoryInfo> Repositories);
public sealed record TerminalOwner(string Id, string Label, DateTimeOffset AttachedAt);
public sealed record NotificationEntry(long Id, DateTimeOffset CreatedAt, string Kind, string Title, string Message, string? Sandbox);
public sealed record ClipboardText(string Text);
public sealed record CommandList(IReadOnlyList<string> Commands);

[JsonSourceGenerationOptions(
    PropertyNamingPolicy = JsonKnownNamingPolicy.CamelCase,
    PropertyNameCaseInsensitive = true)]
[JsonSerializable(typeof(SandboxCatalog))]
[JsonSerializable(typeof(LifecycleRequest))]
[JsonSerializable(typeof(DetachTerminalRequest))]
[JsonSerializable(typeof(CreateSandboxRequest))]
[JsonSerializable(typeof(RepositoryCatalog))]
[JsonSerializable(typeof(NotificationEntry[]))]
[JsonSerializable(typeof(ClipboardText))]
[JsonSerializable(typeof(CommandList))]
[JsonSerializable(typeof(ChangeRequestList))]
[JsonSerializable(typeof(Dictionary<string, object?>))]
internal partial class CockpitJsonContext : JsonSerializerContext;
