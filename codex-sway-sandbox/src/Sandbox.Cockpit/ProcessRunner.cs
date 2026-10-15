using System.Diagnostics;
using System.Text;

namespace Sandbox.Cockpit;

public sealed record CommandResult(int ExitCode, byte[] Output, string Error)
{
    public string Text => Encoding.UTF8.GetString(Output);
}

public sealed class ProcessRunner(ILogger<ProcessRunner> logger)
{
    private const int MaxCapturedBytes = 16 * 1024 * 1024;

    public async Task<CommandResult> RunAsync(
        string executable,
        IEnumerable<string> arguments,
        string workingDirectory,
        TimeSpan timeout,
        CancellationToken cancellationToken = default)
    {
        var startInfo = new ProcessStartInfo(executable)
        {
            WorkingDirectory = workingDirectory,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
        };
        foreach (var argument in arguments)
        {
            startInfo.ArgumentList.Add(argument);
        }

        using var process = new Process { StartInfo = startInfo };
        if (!process.Start())
        {
            throw new InvalidOperationException($"Could not start {Path.GetFileName(executable)}.");
        }

        using var timeoutSource = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeoutSource.CancelAfter(timeout);
        var outputTask = ReadBoundedAsync(process.StandardOutput.BaseStream, MaxCapturedBytes, timeoutSource.Token);
        var errorTask = process.StandardError.ReadToEndAsync(timeoutSource.Token);
        try
        {
            await process.WaitForExitAsync(timeoutSource.Token);
            return new CommandResult(process.ExitCode, await outputTask, await errorTask);
        }
        catch (OperationCanceledException)
        {
            if (!process.HasExited)
            {
                process.Kill(entireProcessTree: true);
            }
            if (cancellationToken.IsCancellationRequested)
            {
                throw;
            }
            logger.LogWarning("Command {Executable} timed out", executable);
            throw new TimeoutException($"{Path.GetFileName(executable)} timed out after {timeout.TotalSeconds:0} seconds.");
        }
    }

    public async Task<CommandResult> RunInUserScopeAsync(
        string executable,
        IEnumerable<string> arguments,
        string workingDirectory,
        TimeSpan timeout,
        CancellationToken cancellationToken = default)
    {
        var unit = $"codex-cockpit-operation-{Guid.NewGuid():N}";
        var scopedArguments = new List<string>
        {
            "--user", "--scope", "--quiet", "--collect", $"--unit={unit}", "--", executable,
        };
        scopedArguments.AddRange(arguments);
        try
        {
            return await RunAsync(
                "/usr/bin/systemd-run", scopedArguments, workingDirectory, timeout, cancellationToken);
        }
        catch (Exception exception) when (exception is OperationCanceledException or TimeoutException)
        {
            await StopScopeAsync(unit);
            throw;
        }
    }

    private async Task StopScopeAsync(string unit)
    {
        try
        {
            await RunAsync(
                "/usr/bin/systemctl", ["--user", "stop", $"{unit}.scope"],
                Directory.GetCurrentDirectory(), TimeSpan.FromSeconds(10), CancellationToken.None);
        }
        catch (Exception exception)
        {
            logger.LogWarning(exception, "Could not stop timed-out systemd scope {Unit}", unit);
        }
    }

    private static async Task<byte[]> ReadBoundedAsync(Stream stream, int limit, CancellationToken cancellationToken)
    {
        using var result = new MemoryStream();
        var buffer = new byte[81920];
        while (true)
        {
            var read = await stream.ReadAsync(buffer, cancellationToken);
            if (read == 0)
            {
                return result.ToArray();
            }
            if (result.Length + read > limit)
            {
                throw new InvalidOperationException("Command output exceeded the 16 MiB safety limit.");
            }
            await result.WriteAsync(buffer.AsMemory(0, read), cancellationToken);
        }
    }
}
