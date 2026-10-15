using System.Buffers.Binary;
using System.Diagnostics;
using System.Net.WebSockets;
using System.Text.Json;

namespace Sandbox.Cockpit;

public sealed class TerminalSession(ILogger<TerminalSession> logger)
{
    private const int MaxInputFrame = 64 * 1024;

    public Task RunSandboxAsync(
        WebSocket socket,
        TerminalLease lease,
        SandboxService sandboxes,
        int rows,
        int columns,
        CancellationToken requestAborted) =>
        RunAsync(
            socket, lease, Path.Combine(sandboxes.RepositoryPath, "scripts", "ssh"),
            [lease.Sandbox["sandbox:".Length..]], sandboxes.RepositoryPath,
            rows, columns, requestAborted);

    public Task RunHostAsync(
        WebSocket socket,
        TerminalLease lease,
        SandboxService sandboxes,
        int rows,
        int columns,
        CancellationToken requestAborted) =>
        RunAsync(
            socket, lease, Path.Combine(sandboxes.RepositoryPath, "scripts", "host-terminal"),
            [], sandboxes.RepositoryPath, rows, columns, requestAborted);

    private async Task RunAsync(
        WebSocket socket,
        TerminalLease lease,
        string program,
        IReadOnlyList<string> arguments,
        string workingDirectory,
        int rows,
        int columns,
        CancellationToken requestAborted)
    {
        using var cancellation = CancellationTokenSource.CreateLinkedTokenSource(requestAborted);
        var takenOver = false;
        var helper = Path.Combine(AppContext.BaseDirectory, "webpty");
        if (!File.Exists(helper))
        {
            throw new InvalidOperationException($"The native PTY helper was not found at {helper}.");
        }

        var startInfo = new ProcessStartInfo(helper)
        {
            WorkingDirectory = workingDirectory,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
        };
        foreach (var argument in new[]
        {
            Math.Clamp(rows, 5, 500).ToString(),
            Math.Clamp(columns, 10, 500).ToString(),
            program,
        })
        {
            startInfo.ArgumentList.Add(argument);
        }
        foreach (var argument in arguments)
        {
            startInfo.ArgumentList.Add(argument);
        }

        using var process = new Process { StartInfo = startInfo };
        process.Start();
        var errorTask = LogErrorsAsync(process.StandardError, lease.Sandbox, cancellation.Token);
        try
        {
            var sendTask = SendOutputAsync(process.StandardOutput.BaseStream, socket, cancellation.Token);
            var receiveTask = ReceiveInputAsync(socket, process.StandardInput.BaseStream, cancellation.Token);
            var takeoverTask = Task.Delay(Timeout.InfiniteTimeSpan, lease.CancellationToken);
            var completed = await Task.WhenAny(
                sendTask, receiveTask, process.WaitForExitAsync(cancellation.Token), takeoverTask);
            takenOver = completed == takeoverTask;
            if (takenOver && socket.State is WebSocketState.Open or WebSocketState.CloseReceived)
            {
                await socket.CloseOutputAsync(
                    WebSocketCloseStatus.NormalClosure,
                    "taken_over_by_other_device",
                    CancellationToken.None);
            }
            cancellation.Cancel();
            await Task.WhenAll(IgnoreCancellation(sendTask), IgnoreCancellation(receiveTask));
        }
        finally
        {
            await process.StandardInput.BaseStream.DisposeAsync();
            if (!process.HasExited)
            {
                process.Kill(entireProcessTree: true);
                await process.WaitForExitAsync(CancellationToken.None);
            }
            await IgnoreCancellation(errorTask);
            if (socket.State is WebSocketState.Open or WebSocketState.CloseReceived)
            {
                var reason = takenOver
                    ? "taken_over_by_other_device"
                    : "terminal_closed";
                await socket.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, reason, CancellationToken.None);
            }
        }
    }

    private static async Task SendOutputAsync(Stream output, WebSocket socket, CancellationToken cancellationToken)
    {
        var buffer = new byte[16 * 1024];
        while (true)
        {
            var read = await output.ReadAsync(buffer, cancellationToken);
            if (read == 0)
            {
                return;
            }
            await socket.SendAsync(
                buffer.AsMemory(0, read), WebSocketMessageType.Binary, true, cancellationToken);
        }
    }

    private static async Task ReceiveInputAsync(WebSocket socket, Stream input, CancellationToken cancellationToken)
    {
        var buffer = new byte[MaxInputFrame];
        while (socket.State == WebSocketState.Open)
        {
            var result = await socket.ReceiveAsync(buffer, cancellationToken);
            if (result.MessageType == WebSocketMessageType.Close)
            {
                return;
            }
            if (!result.EndOfMessage)
            {
                throw new InvalidOperationException("Terminal input frame is too large.");
            }
            if (result.MessageType == WebSocketMessageType.Binary)
            {
                await WriteFrameAsync(input, (byte)'D', buffer.AsMemory(0, result.Count), cancellationToken);
                continue;
            }

            using var document = JsonDocument.Parse(buffer.AsMemory(0, result.Count));
            var root = document.RootElement;
            if (root.GetProperty("type").GetString() == "resize")
            {
                var size = new byte[8];
                BinaryPrimitives.WriteInt32BigEndian(size, Math.Clamp(root.GetProperty("rows").GetInt32(), 5, 500));
                BinaryPrimitives.WriteInt32BigEndian(size.AsSpan(4), Math.Clamp(root.GetProperty("columns").GetInt32(), 10, 500));
                await WriteFrameAsync(input, (byte)'R', size, cancellationToken);
            }
        }
    }

    private static async Task WriteFrameAsync(Stream stream, byte type, ReadOnlyMemory<byte> payload, CancellationToken cancellationToken)
    {
        var header = new byte[5];
        header[0] = type;
        BinaryPrimitives.WriteInt32BigEndian(header.AsSpan(1), payload.Length);
        await stream.WriteAsync(header, cancellationToken);
        await stream.WriteAsync(payload, cancellationToken);
        await stream.FlushAsync(cancellationToken);
    }

    private async Task LogErrorsAsync(StreamReader errors, string sandbox, CancellationToken cancellationToken)
    {
        while (await errors.ReadLineAsync(cancellationToken) is { } line)
        {
            logger.LogWarning("PTY {Sandbox}: {Message}", sandbox, line);
        }
    }

    private static async Task IgnoreCancellation(Task task)
    {
        try
        {
            await task;
        }
        catch (OperationCanceledException)
        {
        }
        catch (ObjectDisposedException)
        {
        }
    }
}
