/**
 * Inicializa el widget de chat de IA de forma resiliente
 * (funciona en carga normal, carga tardía y navegación AJAX).
 */
(function () {
  if (window.__ctChatWidgetInitialized) return;
  window.__ctChatWidgetInitialized = true;

  function initChatWidget() {
    const toggleBtn = document.getElementById('chat-widget-toggle');
    const chatBox = document.getElementById('chat-widget-box');
    const closeBtn = document.getElementById('chat-widget-close');
    const messagesContainer = document.getElementById('chat-widget-messages');
    const input = document.getElementById('chat-widget-input');
    const sendBtn = document.getElementById('chat-widget-send');

    if (!toggleBtn || !chatBox || !messagesContainer || !input || !sendBtn) {
      return;
    }
    if (toggleBtn.dataset.ctChatBound === 'true') {
      return;
    }
    toggleBtn.dataset.ctChatBound = 'true';

    // Configuración
    const STORAGE_KEY = 'constru-trans-chat-history';
    const SESSION_KEY = 'constru-trans-session-id';
    const MAX_MESSAGES = 20;
    let typingIndicator = null;
    let chatHistory = [];
    let sessionId = generateSessionId();

    try {
      sessionId = localStorage.getItem(SESSION_KEY) || sessionId;
      localStorage.setItem(SESSION_KEY, sessionId);
    } catch (_) {}

    function setChatOpen(isOpen) {
      chatBox.classList.toggle('active', Boolean(isOpen));
      toggleBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      try {
        localStorage.setItem('constru-trans-chat-open', isOpen ? 'true' : 'false');
      } catch (_) {}
      if (isOpen) {
        setTimeout(() => {
          try { input.focus(); } catch (_) {}
        }, 60);
      } else {
        ocultarSugerencias();
      }
    }

    // Cargar historial al iniciar
    loadChatHistory();

    // Abrir / Cerrar chat y guardar estado
    toggleBtn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      setChatOpen(!chatBox.classList.contains('active'));
    });

    if (closeBtn) {
      closeBtn.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        setChatOpen(false);
      });
    }

    // Restaurar estado del chat al cargar
    try {
      if (localStorage.getItem('constru-trans-chat-open') === 'true') {
        chatBox.classList.add('active');
        toggleBtn.setAttribute('aria-expanded', 'true');
      }
    } catch (_) {}

    // Enviar mensaje con botón
    sendBtn.addEventListener('click', function (e) {
      e.preventDefault();
      ocultarSugerencias();
      sendMessage();
    });

    // Enviar mensaje con Enter / cerrar sugerencias con Escape
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        ocultarSugerencias();
        sendMessage();
      } else if (e.key === 'Escape') {
        ocultarSugerencias();
      }
    });

    // =========================================================================
    // Autocompletado flotante dinámico al escribir (oculto si el input está vacío)
    // =========================================================================
    const suggestionsBox = document.getElementById('ct-chat-suggestions');
    const userRole = (chatBox.dataset.userRole || 'admin').toLowerCase();
    const esCuentaNueva = chatBox.dataset.cuentaNueva === 'true';

    const SUGERENCIAS_POR_ROL = {
      cliente: [
        { texto: '¿Cómo crear un pedido?', icono: 'bi-cart-plus' },
        { texto: '¿Cómo subir comprobante de pago?', icono: 'bi-receipt' },
        { texto: 'Consultar mis pedidos', icono: 'bi-clipboard-check' },
        { texto: 'Estado de entregas', icono: 'bi-truck' },
        { texto: 'Guía rápida para empezar', icono: 'bi-compass' },
        { texto: '¿Cuándo se creó mi cuenta?', icono: 'bi-person-check' }
      ],
      conductor: [
        { texto: 'Consultar entregas pendientes', icono: 'bi-truck' },
        { texto: '¿Cómo reportar una novedad?', icono: 'bi-exclamation-triangle' },
        { texto: 'Estado de entregas', icono: 'bi-geo-alt' },
        { texto: 'Guía rápida para empezar', icono: 'bi-compass' },
        { texto: '¿Cuándo se creó mi cuenta?', icono: 'bi-person-check' }
      ],
      admin: [
        { texto: 'Consultar materiales', icono: 'bi-boxes' },
        { texto: 'Consultar entregas por conductor', icono: 'bi-truck' },
        { texto: 'Consultar stock bajo', icono: 'bi-exclamation-triangle' },
        { texto: 'Consultar pedidos pendientes', icono: 'bi-clipboard-check' },
        { texto: 'Ver pagos pendientes de revisión', icono: 'bi-credit-card' },
        { texto: 'Reportes de transporte', icono: 'bi-bar-chart-line' },
        { texto: 'Ver proveedores activos', icono: 'bi-building' },
        { texto: 'Consultar novedades abiertas', icono: 'bi-bell' },
        { texto: '¿Cómo crear un pedido?', icono: 'bi-question-circle' },
        { texto: 'Guía rápida para empezar', icono: 'bi-compass' },
        { texto: '¿Cuándo se creó mi cuenta?', icono: 'bi-person-check' }
      ]
    };

    const baseSugerencias = SUGERENCIAS_POR_ROL[userRole] || SUGERENCIAS_POR_ROL.admin;
    const SUGERENCIAS_CT = esCuentaNueva
      ? [
          { texto: 'Guía rápida para empezar', icono: 'bi-compass' },
          { texto: '¿Cómo usar el sistema?', icono: 'bi-lightbulb' },
          ...baseSugerencias.filter(s => s.texto !== 'Guía rápida para empezar')
        ]
      : baseSugerencias;

    function escapeHtmlSafe(str) {
      return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function normTexto(str) {
      return String(str || '')
        .toLowerCase()
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '');
    }

    function ocultarSugerencias() {
      if (!suggestionsBox) return;
      suggestionsBox.classList.add('d-none');
      suggestionsBox.innerHTML = '';
    }

    function renderSugerencias(textoUsuario) {
      if (!suggestionsBox) return;
      const raw = String(textoUsuario || '').trim();
      if (!raw) {
        ocultarSugerencias();
        return;
      }

      const qNorm = normTexto(raw);
      const coincidencias = SUGERENCIAS_CT.filter(item => normTexto(item.texto).includes(qNorm)).slice(0, 4);
      if (!coincidencias.length) {
        ocultarSugerencias();
        return;
      }

      suggestionsBox.innerHTML = '';
      coincidencias.forEach(item => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'ct-suggestion-item';
        btn.setAttribute('role', 'option');

        const idx = normTexto(item.texto).indexOf(qNorm);
        let labelHtml = escapeHtmlSafe(item.texto);
        if (idx >= 0) {
          const before = escapeHtmlSafe(item.texto.slice(0, idx));
          const match = escapeHtmlSafe(item.texto.slice(idx, idx + raw.length));
          const after = escapeHtmlSafe(item.texto.slice(idx + raw.length));
          labelHtml = `${before}<strong>${match}</strong>${after}`;
        }

        btn.innerHTML = `
          <span class="ct-suggestion-left">
            <i class="bi ${item.icono} ct-suggestion-icon" aria-hidden="true"></i>
            <span class="ct-suggestion-label">${labelHtml}</span>
          </span>
          <i class="bi bi-chevron-right ct-suggestion-chevron" aria-hidden="true"></i>
        `;
        btn.addEventListener('click', function () {
          input.value = item.texto;
          ocultarSugerencias();
          sendMessage();
        });
        suggestionsBox.appendChild(btn);
      });

      suggestionsBox.classList.remove('d-none');
    }

    input.addEventListener('input', function () {
      renderSugerencias(input.value);
    });

    document.addEventListener('click', function (e) {
      if (suggestionsBox && !suggestionsBox.contains(e.target) && e.target !== input) {
        ocultarSugerencias();
      }
    });

    /**
     * Genera un ID único de sesión
     * @returns {string} ID de sesión
     */
    function generateSessionId() {
      return 'session_' + Date.now() + '_' + Math.random().toString(36).substr(2, 9);
    }

    /**
     * Carga el historial de chat desde localStorage
     */
    function loadChatHistory() {
      try {
        const keysToRemove = [];
        for (let i = 0; i < localStorage.length; i++) {
          const key = localStorage.key(i);
          if (key && key.startsWith('constru-trans-chat-history')) {
            keysToRemove.push(key);
          }
        }
        keysToRemove.forEach(key => localStorage.removeItem(key));
        chatHistory = [];
      } catch (e) {
        console.error('Error al cargar auditoria:', e);
        chatHistory = [];
      }
    }

    /**
     * Limpia el texto eliminando guiones al final de las líneas
     */
    function cleanText(text) {
      return String(text || '').split('\n').map(line => {
        let cleanedLine = line.replace(/\s*-$/, '');
        cleanedLine = cleanedLine.trimEnd();
        return cleanedLine;
      }).join('\n');
    }

    /**
     * Guarda el historial de chat en localStorage
     */
    function saveChatHistory() {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(chatHistory));
      } catch (e) {
        console.error('Error al guardar auditoria:', e);
      }
    }

    /**
     * Limpia los mensajes antiguos cuando se supera el máximo
     */
    function cleanOldMessages() {
      if (chatHistory.length > MAX_MESSAGES) {
        const messagesToRemove = chatHistory.length - MAX_MESSAGES;
        chatHistory = chatHistory.slice(messagesToRemove);
        messagesContainer.innerHTML = '';
        chatHistory.forEach(msg => addMessageToDOM(msg.text, msg.sender, false, msg.messageId));
        saveChatHistory();
      }
    }

    /**
     * Envía un mensaje al backend de IA
     */
    function sendMessage() {
      const message = input.value.trim();
      if (!message) return;

      addMessage(message, 'user');
      input.value = '';
      sendBtn.disabled = true;

      showTypingIndicator();

      fetch('/ia/chat/', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': getCookie('csrftoken')
        },
        body: JSON.stringify({
          mensaje: message,
          auditoria: chatHistory.slice(-10),
          session_id: sessionId
        })
      })
      .then(response => {
        if (!response.ok) {
          throw new Error('Error en la respuesta del servidor');
        }
        return response.json();
      })
      .then(data => {
        removeTypingIndicator();
        addMessage(data.respuesta, 'bot', data.message_id);
      })
      .catch(error => {
        removeTypingIndicator();
        addMessage('Lo siento, no pude responder en este momento.', 'bot');
        console.error('Error:', error);
      })
      .finally(() => {
        sendBtn.disabled = false;
        input.focus();
      });
    }

    function showTypingIndicator() {
      const messageDiv = document.createElement('div');
      messageDiv.className = 'chat-message bot';
      messageDiv.id = 'typing-indicator';
      messageDiv.innerHTML = `
        <div class="chat-message-avatar">
          <img src="/static/img/Logo1.jpeg" alt="Logo Constru-Trans" class="chat-message-logo" loading="lazy">
        </div>
        <div class="chat-message-bubble">
          <span class="typing-dots">
            <span class="dot"></span>
            <span class="dot"></span>
            <span class="dot"></span>
          </span>
        </div>
      `;
      messagesContainer.appendChild(messageDiv);
      messagesContainer.scrollTop = messagesContainer.scrollHeight;
      typingIndicator = messageDiv;
    }

    function removeTypingIndicator() {
      if (typingIndicator) {
        typingIndicator.remove();
        typingIndicator = null;
      }
    }

    function addMessage(text, sender, messageId = null) {
      addMessageToDOM(text, sender, true, messageId);
    }

    function addMessageToDOM(text, sender, save = true, messageId = null) {
      const messageDiv = document.createElement('div');
      messageDiv.className = `chat-message ${sender}`;
      if (messageId) {
        messageDiv.dataset.messageId = messageId;
      }

      const cleanedText = cleanText(text);
      const safeText = escapeHtml(cleanedText);

      if (sender === 'bot') {
        messageDiv.innerHTML = `
          <div class="chat-message-avatar">
            <img src="/static/img/Logo1.jpeg" alt="Logo Constru-Trans" class="chat-message-logo" loading="lazy">
          </div>
          <div class="chat-message-content">
            <div class="chat-message-bubble">${safeText}</div>
          </div>
        `;
      } else {
        messageDiv.innerHTML = `
          <div class="chat-message-bubble">${safeText}</div>
        `;
      }

      messagesContainer.appendChild(messageDiv);
      messagesContainer.scrollTop = messagesContainer.scrollHeight;

      if (save) {
        chatHistory.push({
          text: cleanedText,
          sender: sender,
          messageId: messageId,
          timestamp: new Date().toISOString()
        });
        cleanOldMessages();
        saveChatHistory();
      }
    }

    function getCookie(name) {
      let cookieValue = null;
      if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
          const cookie = cookies[i].trim();
          if (cookie.substring(0, name.length + 1) === (name + '=')) {
            cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
            break;
          }
        }
      }
      return cookieValue;
    }

    function escapeHtml(text) {
      const div = document.createElement('div');
      div.textContent = text;
      return div.innerHTML;
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initChatWidget);
  } else {
    initChatWidget();
  }

  // Re-verificar si se navega por AJAX
  document.addEventListener('app:page-loaded', initChatWidget);
})();

