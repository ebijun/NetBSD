$NetBSD$

--- OMXPlayerAudio.h.orig
+++ OMXPlayerAudio.h
@@ -58,6 +58,9 @@
   pthread_cond_t            m_audio_cond;
   pthread_mutex_t           m_lock;
   pthread_mutex_t           m_lock_decoder;
+  /* protects the m_decoder pointer against the main thread while the
+     audio thread re-creates the decoder on a format change */
+  pthread_mutex_t           m_lock_decoder_ptr;
   OMXClock                  *m_av_clock;
   OMXReader                 *m_omx_reader;
   COMXAudio                 *m_decoder;
@@ -105,10 +108,10 @@
   unsigned int GetCached() { return m_cached_size; };
   unsigned int GetMaxCached() { return m_config.queue_size * 1024 * 1024; };
   unsigned int GetLevel() { return m_config.queue_size ? 100.0f * m_cached_size / (m_config.queue_size * 1024.0f * 1024.0f) : 0; };
-  void SetVolume(float fVolume)                          { m_CurrentVolume = fVolume; if(m_decoder) m_decoder->SetVolume(fVolume); }
+  void SetVolume(float fVolume);
   float GetVolume()                                      { return m_CurrentVolume; }
-  void SetMute(bool bOnOff)                              { m_mute = bOnOff; if(m_decoder) m_decoder->SetMute(bOnOff); }
-  void SetDynamicRangeCompression(long drc)              { m_amplification = drc; if(m_decoder) m_decoder->SetDynamicRangeCompression(drc); }
+  void SetMute(bool bOnOff);
+  void SetDynamicRangeCompression(long drc);
   bool Error() { return !m_player_error; };
 };
 #endif
