import axios from 'axios';
import { zodToJsonSchema } from 'zod-to-json-schema';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import PayPalAgentToolkit from '../modelcontextprotocol/toolkit';
import { listTransactions } from '../shared/functions';
import { listTransactionsParameters } from '../shared/parameters';

const DAY = 24 * 60 * 60 * 1000;
const NOW = new Date('2026-12-29T06:00:00.000Z');

const client: any = {
  getBaseUrl: () => 'https://api-m.sandbox.paypal.com',
  getHeaders: async () => ({ Authorization: 'Bearer test' }),
};

/** What a caller sends, parsed by the tool's own schema, and the dates that reach PayPal. */
async function datesSentFor(args: Record<string, unknown>) {
  const get = jest.spyOn(axios, 'get').mockResolvedValue({ status: 200, data: { transaction_details: [] } });
  await listTransactions(client, {}, listTransactionsParameters({}).parse(args));
  const { start_date, end_date } = get.mock.calls[0][1]!.params as Record<string, string>;
  return { start_date, end_date };
}

beforeEach(() => {
  jest.useFakeTimers({ now: NOW, doNotFake: ['nextTick', 'setImmediate', 'queueMicrotask'] });
});
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe('list_transactions schema', () => {
  it('is the same whenever it is built', () => {
    const first = JSON.stringify(zodToJsonSchema(listTransactionsParameters({})));
    jest.setSystemTime(NOW.getTime() + DAY);
    expect(JSON.stringify(zodToJsonSchema(listTransactionsParameters({})))).toBe(first);
  });

  it('gives an MCP client the same tools/list twice', async () => {
    const server = new PayPalAgentToolkit({
      accessToken: 'test',
      configuration: { actions: { transactions: { list: true } } as any, context: { sandbox: true } },
    });
    const mcp = new Client({ name: 'test', version: '1.0.0' });
    const [a, b] = InMemoryTransport.createLinkedPair();
    await Promise.all([server.connect(a), mcp.connect(b)]);

    const first = await mcp.listTools();
    jest.setSystemTime(NOW.getTime() + 11);
    const second = await mcp.listTools();

    expect(first.tools.map((t) => t.name)).toContain('list_transactions');
    expect(second).toEqual(first);
    await mcp.close();
  });
});

describe('list_transactions dates', () => {
  it('neither given: the last 31 days', async () => {
    expect(await datesSentFor({})).toEqual({
      start_date: new Date(NOW.getTime() - 31 * DAY).toISOString(),
      end_date: NOW.toISOString(),
    });
  });

  it('only start_date: the 31 days after it, not the last 31 days', async () => {
    expect(await datesSentFor({ start_date: '2026-10-01T00:00:00.000Z' })).toEqual({
      start_date: '2026-10-01T00:00:00.000Z',
      end_date: '2026-11-01T00:00:00.000Z',
    });
  });

  it('only end_date: the 31 days before it', async () => {
    expect(await datesSentFor({ end_date: '2026-11-01T00:00:00.000Z' })).toEqual({
      start_date: '2026-10-01T00:00:00.000Z',
      end_date: '2026-11-01T00:00:00.000Z',
    });
  });
});
