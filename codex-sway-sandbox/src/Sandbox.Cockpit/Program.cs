using System.Net;
using System.Net.WebSockets;
using System.Text.Json;
using Microsoft.Extensions.Options;
using Sandbox.Cockpit;

var builder = WebApplication.CreateBuilder(new WebApplicationOptions
{
    Args = args,
    WebRootPath = Path.Combine(AppContext.BaseDirectory, "wwwroot"),
});
var configured = builder.Configuration.GetSection(CockpitOptions.Section).Get<CockpitOptions>() ?? new();
builder.WebHost.UseUrls(configured.ListenUrl);
builder.Services.Configure<CockpitOptions>(builder.Configuration.GetSection(CockpitOptions.Section));
builder.Services.AddHttpClient();
builder.Services.AddSingleton<ProcessRunner>();
builder.Services.AddSingleton<TerminalRegistry>();
builder.Services.AddSingleton<NotificationStore>();
builder.Services.AddSingleton<RepositoryService>();
builder.Services.AddSingleton<HostDesktopAssetService>();
builder.Services.AddSingleton<SandboxService>();
builder.Services.AddTransient<TerminalSession>();
builder.Services.AddHostedService<SandboxMonitor>();
builder.Services.AddProblemDetails();

var app = builder.Build();
app.UseExceptionHandler(exceptionApp => exceptionApp.Run(async context =>
{
    var feature = context.Features.Get<Microsoft.AspNetCore.Diagnostics.IExceptionHandlerFeature>();
    var exception = feature?.Error;
    context.Response.StatusCode = exception switch
    {
        KeyNotFoundException => StatusCodes.Status404NotFound,
        ArgumentException => StatusCodes.Status400BadRequest,
        InvalidOperationException => StatusCodes.Status409Conflict,
        TimeoutException => StatusCodes.Status504GatewayTimeout,
        _ => StatusCodes.Status500InternalServerError,
    };
    await Results.Problem(
        statusCode: context.Response.StatusCode,
        title: context.Response.StatusCode == 500 ? "Cockpit request failed" : exception?.Message,
        detail: context.Response.StatusCode == 500 ? "See the cockpit service log for details." : null)
        .ExecuteAsync(context);
}));

app.Use(async (context, next) =>
{
    context.Response.OnStarting(() =>
    {
        var headers = context.Response.Headers;
        headers.ContentSecurityPolicy = "default-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'";
        headers.XContentTypeOptions = "nosniff";
        headers["Referrer-Policy"] = "no-referrer";
        headers.Append("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()");
        headers.Append("Cross-Origin-Opener-Policy", "same-origin");
        return Task.CompletedTask;
    });

    if (HttpMethods.IsPost(context.Request.Method) && context.Request.Headers["X-Cockpit-Request"] != "1")
    {
        context.Response.StatusCode = StatusCodes.Status403Forbidden;
        await context.Response.WriteAsJsonAsync(new { error = "missing_same_origin_header" });
        return;
    }
    if (context.WebSockets.IsWebSocketRequest && !SameOrigin(context.Request))
    {
        context.Response.StatusCode = StatusCodes.Status403Forbidden;
        return;
    }
    await next();
});

app.UseWebSockets(new WebSocketOptions { KeepAliveInterval = TimeSpan.FromSeconds(20) });
app.UseDefaultFiles();
app.UseStaticFiles(new StaticFileOptions
{
    OnPrepareResponse = context =>
    {
        var path = context.Context.Request.Path;
        context.Context.Response.Headers.CacheControl = context.File.Name == "index.html" ||
            path.StartsWithSegments("/css") || path.StartsWithSegments("/js")
            ? "no-cache"
            : "public,max-age=3600";
    },
});

app.MapGet("/healthz", () => Results.Json(new
{
    status = "ok",
    transport = "tailscale-serve",
    directSsh = false,
    utc = DateTimeOffset.UtcNow,
}));

app.MapGet("/", () => Results.Redirect("/index.html", permanent: false));

app.MapGet("/api/catalog", async (SandboxService service, CancellationToken cancellationToken) =>
    Results.Json(await service.CatalogAsync(cancellationToken), CockpitJsonContext.Default.SandboxCatalog));

app.MapGet("/api/repositories", (RepositoryService service) =>
    Results.Json(service.Catalog(), CockpitJsonContext.Default.RepositoryCatalog));

app.MapGet("/assets/host-foot-{style}.ttf", (string style, HttpContext context, HostDesktopAssetService fonts) =>
{
    if (!fonts.TryGetPath(style, out var path))
    {
        return Results.NotFound();
    }
    context.Response.Headers.CacheControl = "no-cache";
    return Results.File(path, "font/ttf", enableRangeProcessing: false);
});

app.MapGet("/assets/host-sway-{style}.ttf", (string style, HttpContext context, HostDesktopAssetService fonts) =>
{
    if (!fonts.TryGetSwayPath(style, out var path))
    {
        return Results.NotFound();
    }
    context.Response.Headers.CacheControl = "no-cache";
    return Results.File(path, "font/ttf", enableRangeProcessing: false);
});

app.MapGet("/assets/host-sway-wallpaper.png", (HttpContext context, HostDesktopAssetService fonts) =>
{
    context.Response.Headers.CacheControl = "no-cache";
    return Results.File(fonts.WallpaperPath, "image/png", enableRangeProcessing: false);
});

app.MapPost("/api/sandboxes", async (
    CreateSandboxRequest request,
    SandboxService service,
    CancellationToken cancellationToken) =>
    Results.Json(await service.CreateAsync(request, cancellationToken), CockpitJsonContext.Default.SandboxCatalog));

app.MapPost("/api/sandboxes/{name}/lifecycle", async (
    string name,
    LifecycleRequest request,
    SandboxService service,
    CancellationToken cancellationToken) =>
    Results.Json(await service.MutateAsync(name, request.Action, cancellationToken), CockpitJsonContext.Default.SandboxCatalog));

app.MapPost("/api/terminals/detach", (
    DetachTerminalRequest request,
    TerminalRegistry registry) =>
{
    var terminal = request.Kind switch
    {
        "host" when string.IsNullOrEmpty(request.Name) => TerminalRegistry.HostKey,
        "sandbox" when SandboxService.IsValidName(request.Name) => TerminalRegistry.SandboxKey(request.Name),
        "host" => throw new ArgumentException("A host terminal must not include a sandbox name."),
        "sandbox" => throw new ArgumentException("The sandbox terminal name is invalid."),
        _ => throw new ArgumentException("Terminal kind must be host or sandbox."),
    };
    if (!registry.Detach(terminal, SafeLabel(request.DeviceId, "browser", 64)))
    {
        return Results.Conflict(new { error = "terminal_owned_by_another_device" });
    }
    return Results.Ok(new { detached = true });
});

app.MapGet("/api/sandboxes/{name}/capture.png", async (
    string name,
    SandboxService service,
    CancellationToken cancellationToken) =>
    Results.File(await service.CaptureAsync(name, cancellationToken), "image/png", enableRangeProcessing: false));

app.MapGet("/api/host/clipboard", async (SandboxService service, CancellationToken cancellationToken) =>
    Results.Json(new ClipboardText(await service.ReadClipboardTextAsync(null, cancellationToken)), CockpitJsonContext.Default.ClipboardText));

app.MapGet("/api/sandboxes/{name}/clipboard", async (
    string name,
    SandboxService service,
    CancellationToken cancellationToken) =>
    Results.Json(new ClipboardText(await service.ReadClipboardTextAsync(name, cancellationToken)), CockpitJsonContext.Default.ClipboardText));

app.MapGet("/api/changes", async (SandboxService service, CancellationToken cancellationToken) =>
    Results.Json(await service.ListChangeRequestsAsync(cancellationToken), CockpitJsonContext.Default.ChangeRequestList));

app.MapPost("/api/changes/{name}/reject", async (string name, SandboxService service, CancellationToken cancellationToken) =>
{
    await service.RejectChangeAsync(name, cancellationToken);
    return Results.Ok(new { rejected = true });
});

app.MapGet("/api/host/commands", async (SandboxService service, CancellationToken cancellationToken) =>
    Results.Json(new CommandList(await service.ListCommandsAsync(null, cancellationToken)), CockpitJsonContext.Default.CommandList));

app.MapGet("/api/sandboxes/{name}/commands", async (
    string name,
    SandboxService service,
    CancellationToken cancellationToken) =>
    Results.Json(new CommandList(await service.ListCommandsAsync(name, cancellationToken)), CockpitJsonContext.Default.CommandList));

app.MapPost("/api/host/clipboard/image", async (HttpContext context, SandboxService service, CancellationToken cancellationToken) =>
{
    await service.WriteClipboardImageAsync(null, await ReadBodyAsync(context, 16 * 1024 * 1024, cancellationToken), cancellationToken);
    return Results.Ok(new { stored = true });
});

app.MapPost("/api/sandboxes/{name}/clipboard/image", async (
    string name,
    HttpContext context,
    SandboxService service,
    CancellationToken cancellationToken) =>
{
    await service.WriteClipboardImageAsync(name, await ReadBodyAsync(context, 16 * 1024 * 1024, cancellationToken), cancellationToken);
    return Results.Ok(new { stored = true });
});

app.MapGet("/api/notifications", async (
    int? limit,
    NotificationStore store,
    CancellationToken cancellationToken) =>
    Results.Json((await store.ReadAsync(limit ?? 50, cancellationToken)).ToArray(), CockpitJsonContext.Default.NotificationEntryArray));

app.MapGet("/api/notifications/stream", async (HttpContext context, NotificationStore store) =>
{
    context.Response.ContentType = "text/event-stream";
    context.Response.Headers.CacheControl = "no-cache";
    await foreach (var entry in store.SubscribeAsync(context.RequestAborted))
    {
        var json = JsonSerializer.Serialize(entry, CockpitJsonContext.Default.NotificationEntry);
        await context.Response.WriteAsync($"event: notification\ndata: {json}\n\n", context.RequestAborted);
        await context.Response.Body.FlushAsync(context.RequestAborted);
    }
});

app.Map("/ws/terminal/{name}", async context =>
{
    if (!context.WebSockets.IsWebSocketRequest)
    {
        context.Response.StatusCode = StatusCodes.Status426UpgradeRequired;
        return;
    }
    var name = context.Request.RouteValues["name"]?.ToString() ?? string.Empty;
    var sandboxes = context.RequestServices.GetRequiredService<SandboxService>();
    sandboxes.ValidateName(name);
    var sandbox = await sandboxes.FindAsync(name, context.RequestAborted);
    if (sandbox is null || sandbox.State != "running")
    {
        context.Response.StatusCode = sandbox is null ? StatusCodes.Status404NotFound : StatusCodes.Status409Conflict;
        return;
    }

    var deviceId = SafeLabel(context.Request.Query["device"].ToString(), "browser", 64);
    var label = SafeLabel(context.Request.Query["label"].ToString(), "Browser", 64);
    var takeover = context.Request.Query["takeover"] == "true";
    var registry = context.RequestServices.GetRequiredService<TerminalRegistry>();
    if (sandbox.AttachedDevice is not null && registry.GetOwner(name) is null && !takeover)
    {
        context.Response.StatusCode = StatusCodes.Status409Conflict;
        await context.Response.WriteAsJsonAsync(new
        {
            version = 1,
            error = "already_attached",
            sandbox = name,
            attachedDevice = sandbox.AttachedDevice,
            canTakeOver = true,
        });
        return;
    }
    using var lease = registry.Acquire(TerminalRegistry.SandboxKey(name), deviceId, label, takeover);
    if (lease is null)
    {
        context.Response.StatusCode = StatusCodes.Status409Conflict;
        await context.Response.WriteAsJsonAsync(new
        {
            version = 1,
            error = "already_attached",
            sandbox = name,
            attachedDevice = registry.GetOwner(name),
            canTakeOver = true,
        });
        return;
    }
    if (takeover)
    {
        await sandboxes.DetachTmuxClientsAsync(name, context.RequestAborted);
    }

    using var socket = await context.WebSockets.AcceptWebSocketAsync();
    var rows = ParseDimension(context.Request.Query["rows"], 24, 5, 500);
    var columns = ParseDimension(context.Request.Query["columns"], 80, 10, 500);
    var terminal = context.RequestServices.GetRequiredService<TerminalSession>();
    await terminal.RunSandboxAsync(socket, lease, sandboxes, rows, columns, context.RequestAborted);
});

app.Map("/ws/host-terminal", async context =>
{
    if (!context.WebSockets.IsWebSocketRequest)
    {
        context.Response.StatusCode = StatusCodes.Status426UpgradeRequired;
        return;
    }

    var deviceId = SafeLabel(context.Request.Query["device"].ToString(), "browser", 64);
    var label = SafeLabel(context.Request.Query["label"].ToString(), "Browser", 64);
    var takeover = context.Request.Query["takeover"] == "true";
    var registry = context.RequestServices.GetRequiredService<TerminalRegistry>();
    using var lease = registry.Acquire(TerminalRegistry.HostKey, deviceId, label, takeover);
    if (lease is null)
    {
        context.Response.StatusCode = StatusCodes.Status409Conflict;
        await context.Response.WriteAsJsonAsync(new
        {
            version = 1,
            error = "already_attached",
            attachedDevice = registry.GetOwner(TerminalRegistry.HostKey),
            canTakeOver = true,
        });
        return;
    }

    using var socket = await context.WebSockets.AcceptWebSocketAsync();
    var rows = ParseDimension(context.Request.Query["rows"], 24, 5, 500);
    var columns = ParseDimension(context.Request.Query["columns"], 80, 10, 500);
    var sandboxes = context.RequestServices.GetRequiredService<SandboxService>();
    var terminal = context.RequestServices.GetRequiredService<TerminalSession>();
    await terminal.RunHostAsync(socket, lease, sandboxes, rows, columns, context.RequestAborted);
});

app.MapFallback(() => Results.Redirect("/index.html", permanent: false));
app.Run();

static bool SameOrigin(HttpRequest request)
{
    if (!request.Headers.TryGetValue("Origin", out var value) ||
        !Uri.TryCreate(value.ToString(), UriKind.Absolute, out var origin))
    {
        return false;
    }
    return string.Equals(origin.Authority, request.Host.Value, StringComparison.OrdinalIgnoreCase) &&
        origin.Scheme is "http" or "https";
}

static async Task<byte[]> ReadBodyAsync(HttpContext context, int limit, CancellationToken cancellationToken)
{
    using var buffer = new MemoryStream();
    var chunk = new byte[81920];
    int read;
    while ((read = await context.Request.Body.ReadAsync(chunk, cancellationToken)) > 0)
    {
        if (buffer.Length + read > limit)
        {
            throw new ArgumentException("The uploaded image exceeded the 16 MiB limit.");
        }
        await buffer.WriteAsync(chunk.AsMemory(0, read), cancellationToken);
    }
    return buffer.ToArray();
}

static int ParseDimension(string? value, int fallback, int minimum, int maximum) =>
    int.TryParse(value, out var parsed) ? Math.Clamp(parsed, minimum, maximum) : fallback;

static string SafeLabel(string value, string fallback, int maximum)
{
    var clean = new string(value.Where(character => !char.IsControl(character)).Take(maximum).ToArray()).Trim();
    return clean.Length == 0 ? fallback : clean;
}

public partial class Program;
