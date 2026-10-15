using System.Collections.Concurrent;

namespace Sandbox.Cockpit;

public sealed class TerminalLease : IDisposable
{
    private readonly TerminalRegistry _registry;
    private int _disposed;

    internal TerminalLease(TerminalRegistry registry, string sandbox, TerminalOwner owner, CancellationToken token)
    {
        _registry = registry;
        Sandbox = sandbox;
        Owner = owner;
        CancellationToken = token;
    }

    public string Sandbox { get; }
    public TerminalOwner Owner { get; }
    public CancellationToken CancellationToken { get; }

    public void Dispose()
    {
        if (Interlocked.Exchange(ref _disposed, 1) == 0)
        {
            _registry.Release(this);
        }
    }
}

public sealed class TerminalRegistry
{
    private sealed record Entry(TerminalOwner Owner, CancellationTokenSource Cancellation, Guid LeaseId);

    private readonly ConcurrentDictionary<string, Entry> _entries = new(StringComparer.Ordinal);
    private readonly ConcurrentDictionary<TerminalLease, Guid> _leases = new();

    public TerminalOwner? GetOwner(string sandbox) =>
        _entries.TryGetValue(sandbox, out var entry) ? entry.Owner : null;

    public const string HostKey = "host";
    public static string SandboxKey(string name) => $"sandbox:{name}";

    public bool Detach(string terminal, string deviceId)
    {
        while (_entries.TryGetValue(terminal, out var entry))
        {
            if (!string.Equals(entry.Owner.Id, deviceId, StringComparison.Ordinal))
            {
                return false;
            }
            if (!_entries.TryRemove(new KeyValuePair<string, Entry>(terminal, entry)))
            {
                continue;
            }
            entry.Cancellation.Cancel();
            entry.Cancellation.Dispose();
            return true;
        }
        return true;
    }

    public TerminalLease? Acquire(string sandbox, string deviceId, string label, bool takeover)
    {
        while (true)
        {
            if (_entries.TryGetValue(sandbox, out var existing))
            {
                if (!takeover)
                {
                    return null;
                }
                if (!_entries.TryRemove(new KeyValuePair<string, Entry>(sandbox, existing)))
                {
                    continue;
                }
                existing.Cancellation.Cancel();
                existing.Cancellation.Dispose();
            }

            var cancellation = new CancellationTokenSource();
            var owner = new TerminalOwner(deviceId, label, DateTimeOffset.UtcNow);
            var leaseId = Guid.NewGuid();
            var entry = new Entry(owner, cancellation, leaseId);
            if (_entries.TryAdd(sandbox, entry))
            {
                var lease = new TerminalLease(this, sandbox, owner, cancellation.Token);
                _leases[lease] = leaseId;
                return lease;
            }
            cancellation.Dispose();
        }
    }

    internal void Release(TerminalLease lease)
    {
        if (!_leases.TryRemove(lease, out var leaseId) ||
            !_entries.TryGetValue(lease.Sandbox, out var entry) ||
            entry.LeaseId != leaseId)
        {
            return;
        }
        if (_entries.TryRemove(new KeyValuePair<string, Entry>(lease.Sandbox, entry)))
        {
            entry.Cancellation.Cancel();
            entry.Cancellation.Dispose();
        }
    }
}
