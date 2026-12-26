import assert from 'node:assert/strict';
import { test } from 'node:test';
import { containsMemorySecret } from '../src/memory-secret.js';

test('detects literal credentials in memory text', () => {
  for (const text of [
    'export DATABASE_PASSWORD="synthetic passphrase"',
    '{"accessToken":"fictional-x7","destination":"test"}',
    'my API key is fictional-x7',
    'clientSecret=fictional-x7',
    'Cookie: session=synthetic-value',
    'password=$abc123!',
    'password=example',
    'password=required',
    'password is "required"',
    'password=123',
    '密码是abc123',
    '我的API密钥是abc123',
    '我的密码为：abc',
    '私钥：abc',
    'Authorization: Bearer abc',
    'Authorization: abc123',
    '我的 API Key 是 abc123',
    'foo: password=something',
    '密码：虚构值',
    '访问令牌是synthetic-value',
    'Authorization: Bearer synthetic-value',
    'Authorization: Basic ZmFrZTpmYWtl',
    '-----BEGIN OPENSSH PRIVATE KEY-----',
    'https://name:password@example.invalid/path',
    'https://example.invalid/path?source=notes&%61ccessToken=fake',
    'ghp_0000000000000000',
    'sk-proj-0000000000000000',
    'eyJfakeheader.fakepayload.fakesignature',
  ]) assert.equal(containsMemorySecret(text), true, text);
});

test('allows policy text, references, and URLs without credentials', () => {
  for (const text of [
    'Never put passwords or API keys in memory.',
    'Password rotation is required.',
    'The password is required.',
    'The password is a required field.',
    'The password is mandatory.',
    'The password is incorrect.',
    'A personal access token is optional.',
    '密码是必填项',
    '密码是必填的。',
    '密码是用来登录的',
    'The password is in the vault.',
    'Password: use the secret manager.',
    'API token is stored in the environment.',
    '密码：请从环境变量读取',
    '密码不要写进记忆。',
    'DATABASE_PASSWORD=${DATABASE_PASSWORD}',
    'API_KEY = process.env.API_KEY',
    'apiKey: getenv("SERVICE_API_KEY")',
    'apiKey: "<API_KEY>"',
    'Authorization: Bearer $SERVICE_TOKEN',
    'Use Bearer authentication.',
    'Keep the basic configuration in the repository.',
    'https://name@example.invalid:8443/path?topic=token',
    'https://example.invalid/path?accessToken=',
    '-----BEGIN PUBLIC KEY-----',
  ]) assert.equal(containsMemorySecret(text), false, text);
});
