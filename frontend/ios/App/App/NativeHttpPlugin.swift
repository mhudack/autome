import Foundation
import Capacitor

/// Native HTTP transport for JSON `/api/*` requests on iOS.
///
/// Routing `/api/*` calls from the `capacitor://localhost` WKWebView through
/// `URLSession` eliminates per-URL CORS `OPTIONS` preflight round-trips on
/// mobile networks while keeping bearer auth explicit and cookie-free.
///
/// Security invariants:
/// - Strict origin + `/api` path allowlist (configured via `AutomeAPIHost` in Info.plist in
///   Release builds; localhost `/api` permitted only under `#if DEBUG`).
/// - Same allowlist + same-origin check enforced on HTTP redirects.
/// - Ephemeral `URLSession` (`httpShouldSetCookies = false`, no cookie storage,
///   no disk `URLCache`).
/// - Response bodies capped at 16 MB via streaming `URLSessionDataDelegate`.
/// - `Authorization` headers/tokens are never logged.
///
/// Registered by hand in `MainViewController.capacitorDidLoad()`.
@objc(NativeHttpPlugin)
public class NativeHttpPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "NativeHttpPlugin"
    public let jsName = "NativeHttp"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "request", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "abort", returnType: CAPPluginReturnPromise)
    ]

    /// Hard cap on buffered response size (16 MB) to bound memory on mobile.
    static let maxResponseBytes = 16 * 1024 * 1024

    private static let allowedMethods: Set<String> = [
        "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"
    ]

    private let sessionLock = NSLock()
    private var _session: URLSession?
    private let sessionDelegate = NativeHttpSessionDelegate()

    deinit {
        sessionLock.lock()
        let activeSession = _session
        _session = nil
        sessionLock.unlock()
        activeSession?.invalidateAndCancel()
    }

    private func getSession() -> URLSession {
        sessionLock.lock()
        defer { sessionLock.unlock() }
        if let existing = _session {
            return existing
        }
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.httpCookieAcceptPolicy = .never
        config.httpCookieStorage = nil
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.waitsForConnectivity = false
        let created = URLSession(configuration: config, delegate: sessionDelegate, delegateQueue: nil)
        _session = created
        return created
    }

    // ─── Allowlist validation ────────────────────────────────────────────

    /// Validates that `url` targets the permitted FullDNA API origin and `/api`
    /// path prefix, blocking SSRF, userinfo smuggling, and path traversal.
    static func isAllowedURL(_ url: URL?) -> Bool {
        guard let url = url else { return false }
        let raw = url.absoluteString
        guard !raw.contains("\\") else { return false }
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: true) else {
            return false
        }
        // Reject credentials / userinfo (e.g. https://example.com@evil.com).
        guard components.user == nil, components.password == nil else { return false }
        guard let scheme = components.scheme?.lowercased(),
              let host = components.host?.lowercased() else {
            return false
        }

        let allowedHost = ((Bundle.main.object(forInfoDictionaryKey: "AutomeAPIHost") as? String) ?? "example.com").lowercased()
        let originAllowed: Bool
        if scheme == "https", !allowedHost.isEmpty, host == allowedHost,
           components.port == nil || components.port == 443 {
            originAllowed = true
        } else {
            #if DEBUG
            if (scheme == "http" || scheme == "https"),
               (host == "localhost" || host == "127.0.0.1") {
                originAllowed = true
            } else {
                originAllowed = false
            }
            #else
            originAllowed = false
            #endif
        }
        guard originAllowed else { return false }

        // Require `/api` prefix both before and after dot-segment normalization
        // and reject any `..` segments (including percent-encoded `%2e%2e`,
        // which URLComponents.path decodes).
        let rawPath = components.path
        let normalizedPath = url.standardized.path
        let rawSegments = rawPath.split(separator: "/")
        let normalizedSegments = normalizedPath.split(separator: "/")
        guard !rawSegments.contains(".."),
              !normalizedSegments.contains(".."),
              (rawPath == "/api" || rawPath.hasPrefix("/api/")),
              (normalizedPath == "/api" || normalizedPath.hasPrefix("/api/")) else {
            return false
        }
        return true
    }

    private static func containsCRLF(_ value: String) -> Bool {
        value.contains("\r") || value.contains("\n")
    }

    // ─── JS surface ──────────────────────────────────────────────────────

    @objc func request(_ call: CAPPluginCall) {
        guard let rawUrl = call.getString("url"),
              let url = URL(string: rawUrl),
              NativeHttpPlugin.isAllowedURL(url) else {
            call.reject("URL is not allowed", "DISALLOWED_URL")
            return
        }

        let method = (call.getString("method") ?? "GET").uppercased()
        guard NativeHttpPlugin.allowedMethods.contains(method) else {
            call.reject("Unsupported HTTP method", "INVALID_METHOD")
            return
        }

        let requestId: String
        if let supplied = call.getString("requestId"), !supplied.isEmpty {
            requestId = supplied
        } else {
            requestId = UUID().uuidString
        }

        let timeoutMs = call.getDouble("timeoutMs") ?? 30_000
        let timeoutSec = min(max(timeoutMs / 1000.0, 1.0), 120.0)

        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = timeoutSec
        req.httpShouldHandleCookies = false
        req.cachePolicy = .reloadIgnoringLocalCacheData

        if let headers = call.getObject("headers") {
            for (rawKey, rawValue) in headers {
                guard let value = rawValue as? String else { continue }
                guard !NativeHttpPlugin.containsCRLF(rawKey),
                      !NativeHttpPlugin.containsCRLF(value) else {
                    call.reject("Invalid request header", "INVALID_HEADER")
                    return
                }
                req.setValue(value, forHTTPHeaderField: rawKey)
            }
        }

        if method != "GET", method != "HEAD", let body = call.getString("body") {
            req.httpBody = Data(body.utf8)
        }

        let session = getSession()
        let task = session.dataTask(with: req)
        sessionDelegate.register(task: task, requestId: requestId, call: call)
        task.resume()
    }

    @objc func abort(_ call: CAPPluginCall) {
        guard let requestId = call.getString("requestId"), !requestId.isEmpty else {
            call.resolve(["aborted": false])
            return
        }
        let aborted = sessionDelegate.abort(requestId: requestId)
        call.resolve(["aborted": aborted])
    }
}

// MARK: - Streaming URLSession delegate

/// Tracks in-flight tasks by `taskIdentifier` and `requestId`, enforces the
/// 16 MB response cap during streaming, and blocks cross-origin redirects.
private final class NativeHttpSessionDelegate: NSObject, URLSessionDataDelegate {
    private final class InFlight {
        let requestId: String
        let call: CAPPluginCall
        var data = Data()
        var aborted = false
        var tooLarge = false
        var nonText = false

        init(requestId: String, call: CAPPluginCall) {
            self.requestId = requestId
            self.call = call
        }
    }

    private let lock = NSLock()
    private var byTaskId: [Int: InFlight] = [:]
    private var taskByRequestId: [String: URLSessionDataTask] = [:]

    func register(task: URLSessionDataTask, requestId: String, call: CAPPluginCall) {
        var superseded: URLSessionDataTask?
        lock.lock()
        if let existingTask = taskByRequestId[requestId] {
            if let existingEntry = byTaskId[existingTask.taskIdentifier] {
                existingEntry.aborted = true
            }
            superseded = existingTask
        }
        byTaskId[task.taskIdentifier] = InFlight(requestId: requestId, call: call)
        taskByRequestId[requestId] = task
        lock.unlock()
        superseded?.cancel()
    }

    func abort(requestId: String) -> Bool {
        lock.lock()
        guard let task = taskByRequestId[requestId] else {
            lock.unlock()
            return false
        }
        byTaskId[task.taskIdentifier]?.aborted = true
        lock.unlock()
        task.cancel()
        return true
    }

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        // Refuse redirects to any disallowed URL or different origin so
        // Authorization headers can never be forwarded off-origin.
        let origURL = task.originalRequest?.url
        let nextURL = request.url
        let sameOrigin = origURL?.scheme?.lowercased() == nextURL?.scheme?.lowercased()
            && origURL?.host?.lowercased() == nextURL?.host?.lowercased()
            && origURL?.port == nextURL?.port
        if sameOrigin && NativeHttpPlugin.isAllowedURL(nextURL) {
            completionHandler(request)
        } else {
            completionHandler(nil)
        }
    }

    private static let nonTextExactMimes: Set<String> = [
        "application/pdf",
        "application/zip",
        "application/octet-stream",
        "application/dicom",
        "text/event-stream"
    ]

    private static func isNonTextMimeType(_ mimeType: String?) -> Bool {
        guard let raw = mimeType?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
              !raw.isEmpty else {
            return false
        }
        if raw.hasPrefix("image/") || raw.hasPrefix("video/") || raw.hasPrefix("audio/") {
            return true
        }
        return nonTextExactMimes.contains(raw)
    }

    func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        if Self.isNonTextMimeType(response.mimeType) {
            lock.lock()
            byTaskId[dataTask.taskIdentifier]?.nonText = true
            lock.unlock()
            completionHandler(.cancel)
            return
        }
        if response.expectedContentLength > Int64(NativeHttpPlugin.maxResponseBytes) {
            lock.lock()
            byTaskId[dataTask.taskIdentifier]?.tooLarge = true
            lock.unlock()
            completionHandler(.cancel)
            return
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        var shouldCancel = false
        lock.lock()
        if let entry = byTaskId[dataTask.taskIdentifier] {
            if entry.data.count + data.count > NativeHttpPlugin.maxResponseBytes {
                entry.tooLarge = true
                shouldCancel = true
            } else {
                entry.data.append(data)
            }
        }
        lock.unlock()
        if shouldCancel {
            dataTask.cancel()
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        lock.lock()
        let entry = byTaskId.removeValue(forKey: task.taskIdentifier)
        if let entry = entry, taskByRequestId[entry.requestId]?.taskIdentifier == task.taskIdentifier {
            taskByRequestId.removeValue(forKey: entry.requestId)
        }
        lock.unlock()

        guard let entry = entry else { return }

        if entry.tooLarge {
            entry.call.reject("Response exceeds 16 MB limit", "RESPONSE_TOO_LARGE")
            return
        }
        if entry.nonText {
            entry.call.reject("Non-text or streaming response requires standard fetch", "NON_TEXT_RESPONSE")
            return
        }
        if entry.aborted || (error as? URLError)?.code == .cancelled {
            entry.call.reject("Request aborted", "ABORTED")
            return
        }
        if let error = error {
            if (error as? URLError)?.code == .timedOut {
                entry.call.reject("Request timed out", "TIMEOUT")
            } else {
                entry.call.reject(error.localizedDescription, "NETWORK_ERROR")
            }
            return
        }

        guard let http = task.response as? HTTPURLResponse else {
            entry.call.reject("Invalid HTTP response", "NETWORK_ERROR")
            return
        }

        var responseHeaders: [String: String] = [:]
        for (rawKey, rawVal) in http.allHeaderFields {
            responseHeaders[String(describing: rawKey).lowercased()] = String(describing: rawVal)
        }

        let bodyString: String
        if entry.data.isEmpty {
            bodyString = ""
        } else {
            bodyString = String(data: entry.data, encoding: .utf8)
                ?? String(decoding: entry.data, as: UTF8.self)
        }

        entry.call.resolve([
            "status": http.statusCode,
            "statusText": HTTPURLResponse.localizedString(forStatusCode: http.statusCode),
            "headers": responseHeaders,
            "body": bodyString
        ])
    }
}
