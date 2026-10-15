namespace Sandbox.Cockpit;

public sealed class CockpitOptions
{
    public const string Section = "Cockpit";

    public string ListenUrl { get; init; } = "http://127.0.0.1:5173";
    public string RepositoryPath { get; init; } = "../..";
    public string RepositoryRoot { get; init; } = string.Empty;
    public string DeviceLabel { get; init; } = "Web cockpit";
    public int NotificationPollSeconds { get; init; } = 10;
    public string NtfyUrl { get; init; } = string.Empty;
}
