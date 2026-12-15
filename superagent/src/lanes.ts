import { scopeId, type Scope } from './scope.js';

export class ScopeLanes {
  private readonly running = new Map<string, Promise<void>>();

  joinOrStart(scope: Scope, task: () => Promise<void>): Promise<void> {
    const key = scopeId(scope);
    let lane = this.running.get(key);
    if (!lane) {
      lane = task().finally(() => this.running.delete(key));
      this.running.set(key, lane);
    }
    return lane;
  }

  async idle(): Promise<void> {
    await Promise.all(this.running.values());
  }
}
