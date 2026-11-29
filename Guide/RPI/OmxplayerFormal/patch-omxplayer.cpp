$NetBSD$

--- omxplayer.cpp.orig
+++ omxplayer.cpp
@@ -83,8 +83,8 @@
 bool              m_no_keys             = false;
 std::string       m_external_subtitles_path;
 bool              m_has_external_subtitles = false;
-std::string       m_font_path           = "/usr/share/fonts/truetype/freefont/FreeSans.ttf";
-std::string       m_italic_font_path    = "/usr/share/fonts/truetype/freefont/FreeSansOblique.ttf";
+std::string       m_font_path           = PREFIX "/share/fonts/X11/TTF/FreeSans.ttf";
+std::string       m_italic_font_path    = PREFIX "/share/fonts/X11/TTF/FreeSansOblique.ttf";
 std::string       m_dbus_name           = "org.mpris.MediaPlayer2.omxplayer";
 bool              m_asked_for_font      = false;
 bool              m_asked_for_italic_font = false;
@@ -128,9 +128,11 @@
   signal(SIGABRT, SIG_DFL);
   signal(SIGSEGV, SIG_DFL);
   signal(SIGFPE, SIG_DFL);
+  /* Only async-signal-safe work here: Close() would pthread_join() and
+     call into libdbus, which can deadlock inside a signal handler. */
   if (NULL != m_keyboard)
   {
-     m_keyboard->Close();
+     m_keyboard->restore_term();
   }
   abort();
 }
@@ -1022,6 +1024,7 @@
   {
     m_keyboard->setKeymap(keymap);
     m_keyboard->setDbusName(m_dbus_name);
+    m_keyboard->Start();
   }
 
   if(!m_omx_reader.Open(m_filename.c_str(), m_dump_format, m_config_audio.is_live, m_timeout, m_cookie.c_str(), m_user_agent.c_str(), m_lavfdopts.c_str(), m_avdict.c_str()))
