# 🤖 Chatbot API Client

A JavaScript/TypeScript client for seamless interaction with the Chatbot server, now supporting API key authentication and session tracking.

---

## 📥 Installation

### 📍 Local Development (npm link)

Use during local development:

```bash
npm run build
npm link

# In your project directory
npm link @schmitech/chatbot-api
```

### 📂 Local Directory Install

Direct local installation:

```bash
npm run build
npm install /path/to/orbit/clients/node-api
```

### 🌐 CDN Integration

Integrate directly into websites via CDN:

```html
<script type="module">
  import { configureApi, streamChat } from 'https://cdn.jsdelivr.net/npm/@schmitech/chatbot-api/dist/api.mjs';

  configureApi(
    'https://your-api-server.com',
    'your-api-key',
    'your-session-id' // Optional session ID
  );

  async function handleChat() {
    for await (const response of streamChat('Hello', false)) {
      console.log(response.text);
    }
  }
</script>
```

---

## ⚙️ Usage

### 🚨 Configuration (Required)

You must configure the API client before usage:

```javascript
import { configureApi, streamChat } from '@schmitech/chatbot-api';

configureApi(
  'https://your-api-server.com',
  'your-api-key',
  'your-session-id' // Optional session ID
);
```

### 📖 Basic Example

```javascript
async function chat() {
  configureApi(
    'https://your-api-server.com',
    'your-api-key',
    'user_123_session_456' // Optional session ID
  );

  for await (const response of streamChat('Hello, how can I help?', false)) {
    console.log(response.text);
    if (response.done) console.log('Chat complete!');
  }
}

chat();
```

---

## ⚛️ React Integration

Configure once globally:

```jsx
import React, { useState } from 'react';
import { configureApi, streamChat } from '@schmitech/chatbot-api';

configureApi(
  'https://your-api-server.com',
  'your-api-key',
  'user_123_session_456' // Optional session ID
);

function ChatComponent() {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');

  const handleSubmit = async (e) => {
    e.preventDefault();
    setMessages(prev => [...prev, { text: input, isUser: true }]);

    let responseText = '';
    for await (const response of streamChat(input, false)) {
      responseText += response.text;
      setMessages(prev => [...prev, { text: responseText, isUser: false }]);
      if (response.done) break;
    }
    setInput('');
  };

  return (
    <form onSubmit={handleSubmit}>
      <input value={input} onChange={(e) => setInput(e.target.value)} />
      <button type="submit">Send</button>
    </form>
  );
}

export default ChatComponent;
```

---

## 📱 Mobile Usage

### 📲 React Native

```javascript
configureApi(
  'https://your-api-server.com',
  'your-api-key',
  'user_123_session_456' // Optional session ID
);

async function handleChat(message) {
  for await (const response of streamChat(message, false)) {
    // Handle response
  }
}
```

---

## 📚 API Reference

### `configureApi(apiUrl, apiKey?, sessionId?)`

| Parameter | Description | Required |
|-----------|-------------|----------|
| `apiUrl`  | Chatbot API URL | ✅ Yes |
| `apiKey`  | API key for authentication | ❌ No |
| `sessionId` | Session ID for tracking conversations | ❌ No |

---

## 📤 Publish to npm

**Build package:**

```bash
npm run build
```

**Test locally (optional):**

```bash
npm pack --dry-run
```

**Update version:**

```bash
npm version [patch|minor|major]
```

**Publish:**

```bash
npm publish --access public
```

---

## 🛠️ Development

### 🧪 Testing

```bash
# Test single query
npm run test-query "your query" "http://your-api-server.com" "your-api-key" ["your-session-id"]

# Test multiple queries from JSON file
npm run test-query-from-pairs questions.json "http://your-api-server.com" "your-api-key" [number_of_questions] ["your-session-id"]
```

---

## 📃 License

Apache License 2.0 - See [LICENSE](../../LICENSE).