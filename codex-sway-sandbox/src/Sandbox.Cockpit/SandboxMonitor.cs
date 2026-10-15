using System.Text.Json;
using Microsoft.Extensions.Options;

namespace Sandbox.Cockpit;

public sealed class SandboxMonitor(
    IServiceScopeFactory scopes,
    NotificationStore notifications,
    IOptions<CockpitOptions> options,
    ILogger<SandboxMonitor> logger) : BackgroundService
{
    private readonly Dictionary<string, string> _states = new(StringComparer.Ordinal);
    private readonly Dictionary<string, long> _agentOffsets = new(StringComparer.Ordinal);

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var delay = TimeSpan.FromSeconds(Math.Clamp(options.Value.NotificationPollSeconds, 2, 300));
        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                using var scope = scopes.CreateScope();
                var sandboxes = scope.ServiceProvider.GetRequiredService<SandboxService>();
                var catalog = await sandboxes.CatalogAsync(stoppingToken);
                await DetectStateChangesAsync(catalog, stoppingToken);
                await ReadAgentEventsAsync(sandboxes.RepositoryPath, catalog, stoppingToken);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                return;
            }
            catch (Exception error)
            {
                logger.LogWarning(error, "Sandbox monitor poll failed");
            }
            await Task.Delay(delay, stoppingToken);
        }
    }

    private async Task DetectStateChangesAsync(SandboxCatalog catalog, CancellationToken cancellationToken)
    {
        foreach (var sandbox in catalog.Sandboxes)
        {
            if (_states.TryGetValue(sandbox.Name, out var previous) &&
                previous is "running" or "paused" && sandbox.State == "stopped")
            {
                await notifications.AddAsync(
                    "died", "Sandbox stopped unexpectedly",
                    $"{sandbox.Name} is no longer running.", sandbox.Name, cancellationToken);
            }
            _states[sandbox.Name] = sandbox.State;
        }
    }

    private async Task ReadAgentEventsAsync(
        string repository,
        SandboxCatalog catalog,
        CancellationToken cancellationToken)
    {
        foreach (var sandbox in catalog.Sandboxes)
        {
            var path = Path.Combine(repository, "instances", sandbox.Name, "home", ".sandbox", "agent-events.jsonl");
            if (!File.Exists(path))
            {
                continue;
            }
            await using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            var offset = _agentOffsets.GetValueOrDefault(path);
            if (stream.Length < offset)
            {
                offset = 0;
            }
            stream.Position = offset;
            using var reader = new StreamReader(stream);
            while (await reader.ReadLineAsync(cancellationToken) is { } line)
            {
                using var document = JsonDocument.Parse(line);
                var root = document.RootElement;
                var kind = root.GetProperty("kind").GetString();
                var agent = root.GetProperty("agent").GetString() ?? "Agent";
                if (kind == "task_complete")
                {
                    await notifications.AddAsync(
                        kind, $"{agent} finished", $"{agent} exited successfully in {sandbox.Name}.",
                        sandbox.Name, cancellationToken);
                }
                else if (kind == "agent_died")
                {
                    await notifications.AddAsync(
                        kind, $"{agent} exited", $"{agent} failed in {sandbox.Name}.",
                        sandbox.Name, cancellationToken);
                }
            }
            _agentOffsets[path] = stream.Position;
        }
    }
}
