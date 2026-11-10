export class BridgeError extends Error {
  constructor(readonly code: string, message: string, readonly retryable: boolean, readonly details: Record<string, unknown> = {}) {
    super(message)
    this.name = 'BridgeError'
  }
}

export class PartialBridgeError<T> extends BridgeError {
  constructor(readonly data: T, readonly failures: unknown[]) {
    super('partial_failure', 'Bridge call partially failed', false)
    this.name = 'PartialBridgeError'
  }
}
