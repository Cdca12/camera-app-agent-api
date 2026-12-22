import Foundation
import Network

let args = CommandLine.arguments
if args.count == 4 && args[1] == "--probe" {
    let connection = NWConnection(host: NWEndpoint.Host(args[2]),
                                  port: NWEndpoint.Port(args[3]) ?? 5000,
                                  using: .tcp)
    let finished = DispatchSemaphore(value: 0)
    connection.stateUpdateHandler = { state in
        switch state {
        case .ready:
            print("Sentry Test Agent puede acceder a la cámara local.")
            finished.signal()
        case .failed(let error):
            fputs("Sentry Test Agent no pudo acceder a la cámara: \(error)\n", stderr)
            finished.signal()
        default:
            break
        }
    }
    connection.start(queue: DispatchQueue.global())
    _ = finished.wait(timeout: .now() + 30)
    connection.cancel()
    exit(0)
}
guard args.count >= 4 else {
    fputs("Faltan los argumentos del agente local.\n", stderr)
    exit(2)
}

let process = Process()
process.executableURL = URL(fileURLWithPath: args[1])
process.arguments = Array(args.dropFirst(2))
process.standardOutput = FileHandle.standardOutput
process.standardError = FileHandle.standardError

do {
    try process.run()
    signal(SIGTERM, SIG_IGN)
    let termination = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .global())
    termination.setEventHandler { process.terminate() }
    termination.resume()
    process.waitUntilExit()
    termination.cancel()
    exit(process.terminationStatus)
} catch {
    fputs("No se pudo iniciar el agente local de Sentry.\n", stderr)
    exit(2)
}
