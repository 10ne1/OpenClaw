#ifndef __BASEGAMEAPP_H__
#define __BASEGAMEAPP_H__

#include <tinyxml.h>
#include <SDL2/SDL.h>
#include <SDL2/SDL_ttf.h>
#include "../SharedDefines.h"

#include "../UserInterface/Console.h"
#include "CommandHandler.h"
#include "../UserInterface/Touch/TouchManager.h"

const int DEFAULT_SCREEN_WIDTH = 1280;
const int DEFAULT_SCREEN_HEIGHT = 768;

#ifndef FAIL
#define FAIL(reason) do { LOG_ERROR(reason); IEventDataPtr pQuitEvent(new EventData_Quit_Game()); IEventMgr::Get()->VTriggerEvent(pQuitEvent); } while (0);
#endif

struct GameOptions
{
    void SetDefaults()
    {
        windowWidth = 1280;
        windowHeight = 780;
        scale = 1.0f;
        useVerticalSync = true;
        isFullscreen = false;
        isFullscreenDesktop = false;

        frequency = 44100;
        soundChannels = 2;
        mixingChannels = 24;
        chunkSize = 2048;
        soundVolume = 50; // In percents
        musicVolume = 50; // In percents
        soundOn = true;
        musicOn = true;
        midiRpcServerPath = "MidiProc.exe";

        fontNames.push_back("clacon.ttf");
        consoleFontName = "clacon.ttf";
        consoleFontSize = 20;

        rezArchive = "CLAW.REZ";
        customArchive = "ASSETS.ZIP";
        resourceCacheSize = 50;
        tempDir = ".";
        savesFile = "SAVES.XML";
        userDirectory = "";

        startupCommandsFile = "startup_commands.txt";
    }

    GameOptions()
    {
        SetDefaults();
    }

    void SetSavesFilePath(std::string savesPath) { savesFile = savesPath; }

    // Display options
    int windowWidth;
    int windowHeight;
    double scale;
    bool useVerticalSync;
    bool isFullscreen;
    bool isFullscreenDesktop;

    // Audio
    unsigned frequency;
    unsigned soundChannels;
    unsigned mixingChannels;
    unsigned chunkSize;
    int soundVolume;
    int musicVolume;
    bool soundOn;
    bool musicOn;
    std::string midiRpcServerPath;

    // Font
    std::vector<const char*> fontNames;
    std::string consoleFontName;
    unsigned consoleFontSize;

    // Assets
    std::string assetsFolder;
    std::string rezArchive;
    std::string customArchive;
    unsigned resourceCacheSize;
    std::string tempDir;
    std::string savesFile;
    // For LINUX ONLY - this is generally ~/.config/openclaw/
    std::string userDirectory;

    // Console config
    ConsoleConfig consoleConfig;

    // File with prewritten commands which are executed upon startup of the game
    std::string startupCommandsFile;
};

// Cheats and stuff
struct GameCheats
{
    GameCheats()
    {
        showPhysicsDebug = false;

        clawInfiniteAmmo = false;
        clawInvincible = false;
        clawInfiniteJump = false;
    }

    // Environment
    bool showPhysicsDebug;

    // Claw
    bool clawInfiniteAmmo;
    bool clawInvincible;
    bool clawInfiniteJump;
};

// Put everything you want to be configurable here without
// worrying about parsing from XML first. Used mainly by console for fast iteration
struct GlobalOptions
{
    GlobalOptions()
    {
        maxJumpSpeed = 8.8;
        maxFallSpeed = 14.0;
        idleSoundQuoteIntervalMs = 15000;
        platformSpeedModifier = 0.015;
        // Two-tier movement, matching the 1997 original: Claw walks, and only
        // after runningSpeedTime of CONTINUOUS movement does the faster
        // running speed take over. Measured on the original (and confirmed on
        // the 1.4.5.4 repack): 268 px/s, then 331 px/s, stepping at 1500ms to
        // the millisecond. Divided by METERS_TO_PIXELS (75) for Box2D.
        runSpeed = 3.57f;           // walk
        runningSpeed = 4.41f;       // after runningSpeedTime
        runningSpeedTime = 1500;
        // Releasing the jump button early keeps this FRACTION of Claw's
        // current upward velocity. MEASURED on the original: reading its rise
        // velocity at the moment of release against the apex it then reached,
        // over holds of 100/150/200/250 ms, the retained fraction comes out at
        // 0.65 / 0.70 / 0.75 / 0.68.
        //
        // This replaces the old <EarlyJumpReleaseSpeed>, which clamped to a
        // fixed 3.90 m/s. The two are indistinguishable while the rise is at a
        // constant speed -- 3.90 / 5.5 is 0.709, this same fraction -- and
        // that is exactly why the old form looked right. Once the rise
        // accelerates (below), a fixed clamp throws away the extra speed and
        // the hop stops tracking the original.
        earlyJumpReleaseFactor = 0.70f;
        // The jump ACCELERATES while the button is held: Claw leaves the
        // ground at jumpStartSpeed and gains jumpHoldAcceleration until
        // maxJumpSpeed caps him. MEASURED on the original, whose per-frame
        // rise over a full jump runs 6,6,5,6,6,7,7,7,8,8,8,7,9,8,8,8 px at
        // 60 Hz -- 355 px/s climbing to ~490, not the flat rise OpenClaw had.
        //
        // Its own fall over the same trace is clean ballistic (0 to 765 px/s
        // at ~2300 px/s^2), which is what rules out a sprite-anchor artefact:
        // the same anchor reads correctly going down.
        jumpStartSpeed = 5.07f;         // 380 px/s
        jumpHoldAcceleration = 8.19f;   // 614 px/s^2
        // Apex of the shortest possible jump, in pixels. MEASURED on both
        // Windows builds with `claw-test.py hop-sweep`: every jump-button hold
        // from 20 to 65 ms returns exactly 45.0 px, and only above that does
        // height track how long the button was held. See PhysicsComponent's
        // early-release branch for how the gate is derived from this.
        minJumpHeight = 45.0f;
        // How hard the held rise BRAKES into its apex, in multiples of Claw's
        // own gravity. The original does not run at full speed into its height
        // limit: its last frames of rise read -8, -8, -8, -6, -6, -2, a
        // deceleration of ~7200-8200 px/s^2 against a fall of 2682, and that
        // phase is worth ~35 ms of airtime. 0 disables the brake.
        jumpBrakeScale = 2.8f;
        // The apex the brake above aims at, in real screen pixels measured
        // from where the jump started. Deliberately NOT m_MaxJumpHeight, which
        // is in ClawPhysics' own accumulated units -- 145 there is a 136 px
        // apex here -- and so cannot place a brake against anything measured
        // on the original.
        jumpBrakeApex = 136.0f;
        // Claw's Box2D body: gravity multiplier and body height in pixels.
        // Both DERIVED by calibration, both interact with maxJumpSpeed (the
        // rise is velocity-clamped, so changing gravity also changes the
        // rise). Re-measure airtime after changing either.
        clawGravityScale = 3.3;
        clawBodyHeight = 101;
        powerupRunSpeed = 5.5f;
        maxJumpHeight = 150;
        powerupMaxJumpHeight = 200;
        startLookUpOrDownTime = 1500;
        freezeTime = 2000;
        maxLookUpOrDownDistance = 250;
        lookUpOrDownSpeed = 250;
        clawRunningSpeed = 5.0;
        //springBoardSpringHeight = 450;
        springBoardSpringSpeed = 11;
        clawHighFallPoseHeight = 600.0f;
        clawHardLandingHeight = 1000.0f;
        loadAllLevelSaves = false;
        showFps = true;
        showPosition = true;
    }

    double maxJumpSpeed;
    double maxFallSpeed;
    int idleSoundQuoteIntervalMs;
    double platformSpeedModifier;
    float runSpeed;
    float runningSpeed;
    int runningSpeedTime;
    float earlyJumpReleaseFactor;
    float jumpStartSpeed;
    float jumpHoldAcceleration;
    float minJumpHeight;
    float jumpBrakeScale;
    float jumpBrakeApex;
    double clawGravityScale;
    int clawBodyHeight;
    float powerupRunSpeed;
    float maxJumpHeight;
    float powerupMaxJumpHeight;
    int startLookUpOrDownTime;
    int freezeTime;
    int maxLookUpOrDownDistance;
    int lookUpOrDownSpeed; 
    std::string scoreScreenPalPath;
    double clawRunningSpeed;
    //int springBoardSpringHeight;
    double springBoardSpringSpeed;
    // The two heights a long fall passes through, both read out of the
    // original's own code and confirmed against the running game:
    //
    //   > 600 px  while still falling, Claw switches to the frozen image 401
    //             pose (0x41a2ad: cmp [FallHeight],0x258 / jle, then the
    //             image is set to 0x191)
    //   >= 1000 px at the moment of landing, LAND.ANI plays: 400 ms of image
    //             65 with the CLAW_LAND sound, and Claw cannot move for its
    //             duration (0x41a006: cmp [FallHeight],0x3e8 / jge)
    //
    // One constant cannot serve both, which is what clawMinFallHeight (500)
    // was trying to do.
    float clawHighFallPoseHeight;
    float clawHardLandingHeight;
    bool loadAllLevelSaves;
    bool showFps;
    bool showPosition;
};

struct ControlOptions
{
    ControlOptions() {
        useAlternateControls = false;
        touchScreen.enable = false;
        touchScreen.distanceThreshold = 0.1;
        touchScreen.timeThreshold = 100;
    }
    bool useAlternateControls;
    struct {
        bool enable;
        float distanceThreshold;
        unsigned int timeThreshold;
    } touchScreen;
};

struct DebugOptions
{
    DebugOptions()
    {
        cpuDelayMs = 0;
        bSkipBossFightIntro = false;
        bSkipMenu = false;
        lastImplementedLevel = 7;
        skipMenuToLevel = 9;
        telemetryMode = false;
        noEnemies = false;
        // --start-pos X,Y. Level 1's start clearing has an archway that caps a
        // full jump at 134 px against the 145 the engine schedules, so any
        // measurement of an UNCLIPPED jump has to be taken somewhere else. The
        // two Windows builds are moved by writing ObjectA's X/Y
        // (claw_mem.teleport); this is the same thing for OpenClaw, so one
        // coordinate drives all three -- their world pixel frames coincide,
        // Level 1 starting Claw at (689, 4730) on the original and
        // (689, 4729.8) here.
        startPosX = startPosY = 0.0;
        bHasStartPos = false;
    }

    int cpuDelayMs;
    bool bSkipMenu;
    int lastImplementedLevel;
    int skipMenuToLevel;
    bool bSkipBossFightIntro;
    bool telemetryMode;
    bool noEnemies;
    double startPosX;
    double startPosY;
    bool bHasStartPos;
};

struct LevelMetadata
{
    int levelNumber;
    std::string levelName;
    std::map<std::string, ActorPrototype> logicToActorPrototypeMap;
    std::map<int, Point> checkpointNumberToSpawnPositionMap;
    std::map<int, Point> tileIdToTopLadderEndMap;
    std::string tileDeathEffectType;
    Point tileDeathEffectOffset;
};

class EventMgr;
class BaseGameLogic;
class HumanView;
class ResourceCache;
class IResourceMgr;
class Audio;

typedef std::map<std::string, std::string> LocalizedStringsMap;
typedef std::map<std::string, TTF_Font*> FontMap;
typedef std::map<ActorPrototype, const TiXmlElement*> ActorXmlPrototypeMap;
typedef std::map<int, shared_ptr<LevelMetadata>> LevelMetadataMap;

class BaseGameApp
{
    // Command handler should have unlimited access
    friend class CommandHandler;
    friend void Loop(void *instance);

public:
    BaseGameApp();

    // Must be defined in inherited class
    virtual const char* VGetGameTitle() = 0;
    virtual const char* VGetGameAppDirectory() = 0;
    virtual BaseGameLogic* VCreateGameAndView() = 0;

    // Icon ?

    virtual bool Initialize(int argc, char** argv);
    virtual void VPostInitialize() { }
    virtual void Terminate();

    // HW Events
    void OnEvent(SDL_Event& event);
    void OnDisplayChange(int newWidth, int newHeight);
    void VOnRestore();
    void VOnMinimized();

    // Main loop
    int32 Run();
    void StepLoop();

    // This is provided to be used the engine
    bool LoadStrings(std::string language);
    std::string GetString(std::string stringId);
    Point GetScale();
    void SetScale(Point scale);
    uint32 GetWindowFlags();

    inline SDL_Renderer* GetRenderer() const { return m_pRenderer; }
    // TODO: Memory leak most likely
    inline WapPal* GetCurrentPalette() const { return m_pPalette; }
    void SetCurrentPalette(WapPal* palette) { m_pPalette = palette; }
    // Deprecated. Use GetResourceMgr()
    std::shared_ptr<ResourceCache> GetResourceCache() const;
    inline IResourceMgr* GetResourceMgr() const { return m_pResourceMgr; }

    BaseGameLogic* GetGameLogic() const { return m_pGame; }
    HumanView* GetHumanView() const;

    SDL_Window* GetWindow() const { return m_pWindow; }
    Point GetWindowSize() { return m_WindowSize; }
    void SetWindowSize(int width, int height, double scale);
    Point GetWindowSizeScaled() { return Point(m_WindowSize.x / GetScale().x, m_WindowSize.y / GetScale().y); }
    void RequestWindowSizeChange(Point newSize, bool fullscreen);

    inline EventMgr* GetEventMgr() const { return m_pEventMgr; }

    TTF_Font* GetConsoleFont() const { return m_pConsoleFont; }

    Audio* GetAudio() const { return m_pAudio; }

    bool LoadGameOptions(const char* inConfigFile = "config.xml");
    void SaveGameOptions(const char* outConfigFile = "config.xml");

    bool LoadLevel(const char* levelResource);

    const GameCheats* GetGameCheats() const { return &m_GameCheats; }
    const ConsoleConfig* GetConsoleConfig() const { return &m_GameOptions.consoleConfig; }
    GameOptions* GetGameConfig() { return &m_GameOptions; }
    const GlobalOptions* GetGlobalOptions() const { return &m_GlobalOptions; }
    const ControlOptions* GetControlOptions() const { return &m_ControlOptions; }
    const DebugOptions* GetDebugOptions() const { return &m_DebugOptions; }

    TiXmlElement* GetActorPrototypeElem(ActorPrototype proto);

    const shared_ptr<LevelMetadata> GetLevelMetadata(int levelNumber) const;

    void RegisterTouchRecognizers(ITouchHandler &touchHandler);

protected:
    virtual void VRegisterGameEvents() { }
    virtual bool VPerformStartupTests();

    BaseGameLogic* m_pGame;
    IResourceMgr* m_pResourceMgr;
    EventMgr* m_pEventMgr;
    TTF_Font* m_pConsoleFont;
    Audio* m_pAudio;
    TouchManager *m_pTouchManager;

    LocalizedStringsMap m_LocalizedStringsMap;
    FontMap m_FontMap;

    GameOptions m_GameOptions;

private:
    bool InitializeDisplay(GameOptions& gameOptions);
    bool InitializeAudio(GameOptions& gameOptions);
    bool InitializeResources(GameOptions& gameOptions);
    bool InitializeFont(GameOptions& gameOptions);
    bool InitializeLocalization(GameOptions& gameOptions);
    bool InitializeTouchManager(GameOptions& gameOptions);
    bool InitializeEventMgr();
    bool ReadConsoleConfig();
    bool ReadActorXmlPrototypes(GameOptions& gameOptions);
    bool ReadLevelMetadata(GameOptions& gameOptions);

    void RegisterEngineEvents();

    // Event delegates
    void RegisterAllDelegates();
    void RemoveAllDelegates();

    void QuitGameDelegate(IEventDataPtr pEventData);

    TiXmlDocument CreateAndReturnDefaultConfig(const char* inConfigFile);

    SDL_Window* m_pWindow;
    SDL_Renderer* m_pRenderer;
    WapPal* m_pPalette;

    bool m_IsRunning;
    bool m_QuitRequested;
    bool m_IsQuitting;

    Point m_WindowSize;

    GameCheats m_GameCheats;
    GlobalOptions m_GlobalOptions;
    ControlOptions m_ControlOptions;
    DebugOptions m_DebugOptions;

    ActorXmlPrototypeMap m_ActorXmlPrototypeMap;
    LevelMetadataMap m_LevelMetadataMap;
};

extern BaseGameApp* g_pApp;

#endif
