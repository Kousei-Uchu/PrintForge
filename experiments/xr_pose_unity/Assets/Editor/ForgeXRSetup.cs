#if UNITY_EDITOR
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.SceneManagement;

public static class ForgeXRSetup {
    [MenuItem("Forge/Setup Physics Play Scene")]
    public static void SetupScene() {
        var scene = EditorSceneManager.NewScene(NewSceneSetup.DefaultGameObjects, NewSceneMode.Single);

        // Floor / desk
        var floor = GameObject.CreatePrimitive(PrimitiveType.Plane);
        floor.name = "DeskFloor";
        floor.transform.position = new Vector3(0f, 0f, 0f);
        floor.transform.localScale = new Vector3(0.3f, 1f, 0.3f);
        var floorCol = floor.GetComponent<Collider>();
        if (floorCol != null) {
            var mat = new PhysicsMaterial("Desk") { dynamicFriction = 0.6f, staticFriction = 0.7f, bounciness = 0.0f };
            floorCol.material = mat;
        }

        // Anchor (where A4 sheet / model sits)
        var anchor = new GameObject("DeskAnchor");
        anchor.transform.position = new Vector3(0f, 0.8f, 0.4f); // in front of camera, table height
        anchor.transform.rotation = Quaternion.Euler(-90f, 0f, 0f); // adjust if model orientation is wrong

        // Physics root
        var root = new GameObject("PhysicsRoot");
        var loader = root.AddComponent<PhysicsPoseLoader>();
        loader.anchor = anchor.transform;
        loader.loadOnStart = true;
        loader.massPerPart = 0.05f;
        loader.useConvexMeshColliders = true;
        loader.initialOffsetMeters = new Vector3(0f, 0.02f, 0f);

        var bootstrap = root.AddComponent<PhysicsPlayBootstrap>();
        bootstrap.loader = loader;
        bootstrap.createFloor = false; // we created it explicitly

        // Grabbers (XR Hands pinch; also mouse in editor)
        var left = new GameObject("LeftPinchGrabber");
        var lg = left.AddComponent<SimplePinchGrabber>();
        lg.hand = SimplePinchGrabber.Handedness.Left;
        left.transform.SetParent(anchor.transform, false);

        var right = new GameObject("RightPinchGrabber");
        var rg = right.AddComponent<SimplePinchGrabber>();
        rg.hand = SimplePinchGrabber.Handedness.Right;
        right.transform.SetParent(anchor.transform, false);

        // Camera position for desktop preview
        var cam = Camera.main;
        if (cam != null) {
            cam.transform.position = new Vector3(0f, 1.1f, -0.2f);
            cam.transform.LookAt(anchor.transform.position);
        }

        var dirLight = Object.FindFirstObjectByType<Light>();
        if (dirLight != null) {
            dirLight.transform.rotation = Quaternion.Euler(50f, -30f, 0f);
        }

        System.IO.Directory.CreateDirectory("Assets/Scenes");
        EditorSceneManager.SaveScene(scene, "Assets/Scenes/PhysicsPlay.unity");

        // Add to build settings
        var scenes = new EditorBuildSettingsScene[] {
            new EditorBuildSettingsScene("Assets/Scenes/PhysicsPlay.unity", true)
        };
        EditorBuildSettings.scenes = scenes;

        // Player settings for Quest/Android
        PlayerSettings.companyName = "Forge";
        PlayerSettings.productName = "ForgeXRPhysicalPose";
        PlayerSettings.SetApplicationIdentifier(UnityEditor.Build.NamedBuildTarget.Android, "com.forge.xrphysicalpose");
        PlayerSettings.Android.minSdkVersion = AndroidSdkVersions.AndroidApiLevel29;
        PlayerSettings.SetScriptingBackend(UnityEditor.Build.NamedBuildTarget.Android, ScriptingImplementation.IL2CPP);
        PlayerSettings.Android.targetArchitectures = AndroidArchitecture.ARM64;

        Debug.Log("[ForgeXRSetup] Scene created at Assets/Scenes/PhysicsPlay.unity. Next: enable OpenXR (Meta Quest) in XR Plug-in Management, add XR Origin, then Build.");
        EditorUtility.DisplayDialog("Forge XR Setup", "Created Assets/Scenes/PhysicsPlay.unity and set basic Android settings.\n\nNext steps still manual in Unity:\n1. Project Settings > XR Plug-in Management > Android: enable OpenXR + Meta Quest Support + Hand Tracking\n2. Add XR Origin (GameObject > XR > XR Origin) for headset tracking\n3. File > Build Settings > Android > Build APK\n\nThen sideload with SideQuest/adb.", "OK");
    }
}
#endif
