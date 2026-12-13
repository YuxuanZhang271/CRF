#include "sn_execution/mover.h"

// Include standard libraries:
#include <string>
#include <vector>

// Include RCLCPP and RCLCPP_ACTION:
#include "rclcpp/rclcpp.hpp"
#include "rclcpp_action/rclcpp_action.hpp"

// Include MoveIt!2:
#include <moveit/move_group_interface/move_group_interface_improved.h>
#include <moveit/planning_scene_interface/planning_scene_interface.h>

// Include the move ROS2 ACTION:
#include "sn_data/action/move.hpp"

// Include the ROS2 MSG messages:
#include "sn_data/msg/joint.hpp"

// Declaration of GLOBAL VARIABLES --> CONSTANT VALUES for angle transformation (DEG->RAD):
const double pi = 3.14159265358979;
const double k = pi/180.0;

// MoveR:
MoveRSTRUCT MoveRAction (sn_data::msg::Joint GOAL, std::vector<double> JP, sn_data::msg::Specs SPECIFICATIONS){

    MoveRSTRUCT RESULT;
    
    // 1. VARIABLES:
    auto joint = GOAL.joint;
    auto value = GOAL.value;
    std::vector<double> CURRENT;

    // 2. CALCULATIONS:
    // Obtain current joint values:
    for (int i=0; i<JP.size(); i++){
        
        CURRENT.push_back(JP[i] * (1/k));

    };

    // Joint Limits:
    auto inputOK = true;
    int j = 0;
    if (joint == "joint1"){
        j = 0;
    } else if (joint == "joint2"){
        j = 1;
    } else if (joint == "joint3"){
        j = 2;
    } else if (joint == "joint4"){
        j = 3;
    } else if (joint == "joint5"){
        j = 4;
    } else if (joint == "joint6"){
        j = 5;
    } else if (joint == "joint7"){
        j = 6;
    } else {
        inputOK = false;
    };

    auto VAL = CURRENT[j] + value;
    auto LimitsOK = true;
    if (VAL <= SPECIFICATIONS.robot_max[j] && VAL >= SPECIFICATIONS.robot_min[j]) {
        CURRENT[j] = VAL;
    } else {
        LimitsOK = false;
    };

    // 3. SET TARGET and RETURN:
    if (LimitsOK && inputOK){
        
        for (int i=0; i<JP.size(); i++){
            JP[i] = CURRENT[i] * k;
        };

        RESULT.RES = "LIMITS: OK";
        RESULT.JP = JP;

    } else if (inputOK == false){
        RESULT.RES = joint + " is not a valid input, it should be 'jointX'.";
        RESULT.JP = JP;
    } else {
        RESULT.RES = "{" + joint + ", " + std::to_string(VAL) + "} is outside its joint limits, which are: [min: " + std::to_string(SPECIFICATIONS.robot_min[j]) + ", max: " + std::to_string(SPECIFICATIONS.robot_max[j]) + "].";
        RESULT.JP = JP;
    }

    // 5. RETURN RESULT:
    return(RESULT);

};