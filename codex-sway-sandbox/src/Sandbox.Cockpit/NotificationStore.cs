using System.Collections.Concurrent;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using System.Threading.Channels;
using Microsoft.Extensions.Options;

namespace Sandbox.Cockpit;

public sealed class NotificationStore
{
    private readonly SemaphoreSlim _writeLock = new(1, 1);
    private readonly ConcurrentDictionary<Guid, Channel<NotificationEntry>> _subscribers = new();
    private readonly IHttpClientFactory _httpClients;
    private readonly ILogger<NotificationStore> _logger;
    private readonly string _path;
    private readonly string _ntfyUrl;
    private long _nextId = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();

    public NotificationStore(
        IOptions<CockpitOptions> options,
        IHttpClientFactory httpClients,
        ILogger<NotificationStore> logger)
    {
        _httpClients = httpClients;
        _logger = logger;
        _ntfyUrl = options.Value.NtfyUrl;
        var repository = RepositoryLocator.Find(options.Value.RepositoryPath);
        _path = Path.Combine(repository, ".local", "cockpit", "notifications.jsonl");
    }

    public async Task<NotificationEntry> AddAsync(
        string kind,
        string title,
        string message,
        string? sandbox,
        CancellationToken cancellationToken = default)
    {
        var entry = new NotificationEntry(
            Interlocked.Increment(ref _nextId), DateTimeOffset.UtcNow, kind, title, message, sandbox);
        var line = JsonSerializer.Serialize(entry, CockpitJsonContext.Default.NotificationEntry) + "\n";
        await _writeLock.WaitAsync(cancellationToken);
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(_path)!);
            await File.AppendAllTextAsync(_path, line, Encoding.UTF8, cancellationToken);
        }
        finally
        {
            _writeLock.Release();
        }

        foreach (var subscriber in _subscribers.Values)
        {
            subscriber.Writer.TryWrite(entry);
        }
        _ = PublishNtfyAsync(entry);
        return entry;
    }

    public async Task<IReadOnlyList<NotificationEntry>> ReadAsync(int limit, CancellationToken cancellationToken)
    {
        if (!File.Exists(_path))
        {
            return [];
        }
        var lines = await File.ReadAllLinesAsync(_path, cancellationToken);
        return lines.Reverse()
            .Take(Math.Clamp(limit, 1, 200))
            .Select(line => JsonSerializer.Deserialize(line, CockpitJsonContext.Default.NotificationEntry))
            .Where(entry => entry is not null)
            .Cast<NotificationEntry>()
            .ToArray();
    }

    public async IAsyncEnumerable<NotificationEntry> SubscribeAsync(
        [EnumeratorCancellation] CancellationToken cancellationToken)
    {
        var id = Guid.NewGuid();
        var channel = Channel.CreateBounded<NotificationEntry>(new BoundedChannelOptions(32)
        {
            FullMode = BoundedChannelFullMode.DropOldest,
            SingleReader = true,
            SingleWriter = false,
        });
        _subscribers[id] = channel;
        try
        {
            await foreach (var entry in channel.Reader.ReadAllAsync(cancellationToken))
            {
                yield return entry;
            }
        }
        finally
        {
            _subscribers.TryRemove(id, out _);
        }
    }

    private async Task PublishNtfyAsync(NotificationEntry entry)
    {
        if (string.IsNullOrWhiteSpace(_ntfyUrl))
        {
            return;
        }
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Post, _ntfyUrl)
            {
                Content = new StringContent(entry.Message),
            };
            request.Headers.TryAddWithoutValidation("Title", entry.Title);
            request.Headers.TryAddWithoutValidation("Tags", entry.Kind == "died" ? "warning" : "computer");
            using var response = await _httpClients.CreateClient().SendAsync(request);
            response.EnsureSuccessStatusCode();
        }
        catch (Exception error)
        {
            _logger.LogWarning(error, "Could not publish notification to ntfy");
        }
    }
}
