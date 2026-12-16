import type { BotRuntime, BotRuntimeSelector } from './host.js';
import type { OrcaBot } from './orca.js';

export class BotRuntimeRegistry implements BotRuntimeSelector {
  constructor(private readonly runtimes: Readonly<Partial<Record<OrcaBot['agent'], BotRuntime>>>) {}

  select(bot: OrcaBot): BotRuntime {
    const runtime = Object.hasOwn(this.runtimes, bot.agent) ? this.runtimes[bot.agent] : undefined;
    if (!runtime) throw new Error('bot_runtime_unsupported:' + bot.agent);
    return runtime;
  }
}
