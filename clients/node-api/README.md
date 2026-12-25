# 🤖 ORBIT Chatbot API Client

A TypeScript/JavaScript client for seamless interaction with the ORBIT server, supporting API key authentication and session tracking.

## 📥 Installation

```bash
npm install @schmitech/chatbot-api
```

## ⚙️ Basic Usage

### Configuration

First, initialize the API client with your server details:

```typescript
import { ApiClient } from '@schmitech/chatbot-api';

const client = new ApiClient({
  apiUrl: 'https://your-api-server.com',
  apiKey: 'your-api-key',
  sessionId: 'optional-session-id' // Optional, for conversation tracking
});
```

### Streaming Chat Example

```typescript
async function chat() {
  const stream = client.streamChat('Hello, how can I help?');
  
  for await (const response of stream) {
    console.log(response.text);
    if (response.done) {
      console.log('Chat complete!');
    }
  }
}
```
### Local test in Node.js environment

First, verify you have `Node.js` and its package manager, `npm`, installed. Then create a new folder.

```bash
node -v
npm -v
```

Initialize a `Node.js` Project

```bash
npm init -y
```

Modify `package.json`

```json
{
  "name": "orbit-node",
  "version": "1.0.0",
  "main": "index.js",
  "type": "module",
  "scripts": {
    "test": "echo \"Error: no test specified\" && exit 1"
  },
  "keywords": [],
  "author": "",
  "license": "ISC",
  "description": "",
  "dependencies": {
    "@schmitech/chatbot-api": "^2.2.1"
  }
}
```

Install chatbot api

```bash
npm install @schmitech/chatbot-api
```

Create `index.js`

```js
import { configureApi, streamChat } from '@schmitech/chatbot-api';

configureApi('http://localhost:3000', 'your-api-key', 'my-session-123');

for await (const response of streamChat('How many r are in a strawberry?')) {
  process.stdout.write(response.text);
}
```

Run it

```bash
node index.js
```

If you cloned the ORBIT repo, you can instead build the client and run its test script from `clients/node-api`:

```bash
npm install
npm run build
npm run test:npm -- "How many r are in a strawberry?" "http://localhost:3000" "my-session-123" "your-api-key"
```

## ⚛️ React Integration

> [!WARNING]
> Anything in browser or mobile code, including your API key, can be read by users. The client-side examples below are for local development. In production, send requests through your own backend and keep the ORBIT API key there.

Here's how to use the API in a React component:

```tsx
import React, { useState, useMemo } from 'react';
import { ApiClient } from '@schmitech/chatbot-api';

function ChatComponent() {
  const [messages, setMessages] = useState<Array<{ text: string; isUser: boolean }>>([]);
  const [input, setInput] = useState('');

  // Initialize client (memoize to avoid re-creation on every render)
  const client = useMemo(() => new ApiClient({
    apiUrl: 'https://your-api-server.com',
    apiKey: 'your-api-key',
    sessionId: 'user_123_session_456' // Optional
  }), []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim()) return;

    setMessages(prev => [...prev, { text: input, isUser: true }]);

    let responseText = '';
    const stream = client.streamChat(input);

    for await (const response of stream) {
      responseText += response.text;
      setMessages(prev => {
        const newMessages = [...prev];
        if (newMessages.length > 0 && !newMessages[newMessages.length - 1].isUser && responseText.startsWith(newMessages[newMessages.length - 1].text)) {
           // Update existing bot message if it's the last one
           newMessages[newMessages.length - 1] = { text: responseText, isUser: false };
           return newMessages;
        }
        return [...prev, { text: responseText, isUser: false }];
      });
      if (response.done) break;
    }
    setInput('');
  };

  return (
    <form onSubmit={handleSubmit}>
      <input 
        value={input} 
        onChange={(e) => setInput(e.target.value)} 
        placeholder="Type your message..."
      />
      <button type="submit">Send</button>
    </form>
  );
}
```

## 📱 Mobile Usage

### React Native Example

```typescript
import { configureApi, streamChat } from '@schmitech/chatbot-api';

// Configure once at app startup
configureApi(
  'https://your-api-server.com',
  'your-api-key',
  'user_123_session_456' // Optional session ID
);

async function handleChat(message: string) {
  for await (const response of streamChat(message, true)) {
    // Handle streaming response
    console.log(response.text);
    if (response.done) {
      console.log('Chat complete!');
    }
  }
}
```

## 🌐 CDN Integration

You can also use the API directly in the browser via CDN:

```html
<script type="module">
  import { configureApi, streamChat } from 'https://cdn.jsdelivr.net/npm/@schmitech/chatbot-api/dist/api.mjs';

  configureApi(
    'https://your-api-server.com',
    'your-api-key',
    'your-session-id' // Optional
  );

  async function handleChat() {
    for await (const response of streamChat('Hello', true)) {
      console.log(response.text);
    }
  }
</script>
```

## 📚 API Reference

### `configureApi(apiUrl, apiKey?, sessionId?)`

Configure the API client with server details.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `apiUrl` | string | Yes | Chatbot API server URL |
| `apiKey` | string | No | API key for authentication |
| `sessionId` | string | No | Session ID for conversation tracking |

### `streamChat(message: string, stream: boolean = true)`

Stream chat responses from the server.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `message` | string | - | The message to send to the chat |
| `stream` | boolean | true | Whether to stream the response |
| `model` | string | - | 13th argument. Name of one of the adapter's allowed models |
| `effort` | string | - | 16th (last) argument. Thinking effort, e.g. `"high"` |

`effort` must be one of the model's `allowed_efforts`, as returned by
`client.getAdapterModels(adapterName)`. The server rejects other levels, and ignores
`effort` for models that don't list any.

Returns an AsyncGenerator that yields `StreamResponse` objects:

```typescript
interface StreamResponse {
  text: string;    // The text content of the response
  done: boolean;   // Whether this is the final response
}
```

## 🔒 Security

- Always use HTTPS for your API URL
- Keep your API key secure and never expose it in client-side code
- Consider using environment variables for sensitive configuration